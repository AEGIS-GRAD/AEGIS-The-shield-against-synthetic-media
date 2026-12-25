# FaceForensics++ (c23) Dataset Staging & Management

This document describes the setup, acquisition, external storage guidelines, and staging workflow for the **FaceForensics++ (c23)** deepfake video dataset used within the AEGIS evaluation suite.

---

## 1. Dataset Source

- **Primary Working Source**: Kaggle dataset mirror [`xdxd003/ff-c23`](https://www.kaggle.com/datasets/xdxd003/ff-c23/data).
- **Official Academic Dataset**: The official FaceForensics++ dataset is hosted by the Technical University of Munich (TUM). For canonical publication or formal research evaluation, the official academic access request form should be submitted in parallel.

---

## 2. Manual Download & Extraction Instructions

> [!NOTE]
> Do **not** write or run automated script downloads inside this repository. Raw data is downloaded manually.

1. Log into your Kaggle account.
2. Navigate to the dataset page: `https://www.kaggle.com/datasets/xdxd003/ff-c23/data`.
3. Download the raw dataset archive.
4. Extract the dataset onto a local storage location outside this repository (e.g., an external drive or dedicated dataset directory like `D:\archive\FaceForensics++_C23`).

---

## 3. Storage Policy (Raw Data vs. Local Subset)

> [!IMPORTANT]
> **Raw extracted data MUST live OUTSIDE the repository.**
> The full dataset is tens of gigabytes in size and must **never** be copied or committed into `eval/data/` or any other git-tracked directory.

### Directory Mapping
The raw extracted data directory contains subfolders organized by manipulation algorithm:
- **Real Videos**:
  - `original/`
- **Fake Videos**:
  - `Deepfakes/`
  - `Face2Face/`
  - `FaceShifter/`
  - `FaceSwap/`
  - `NeuralTextures/`
  - `DeepFakeDetection/`

---

## 4. Configuring Data Paths (`eval/config/data_paths.yaml`)

The repository references the raw data location through a central configuration file at `eval/config/data_paths.yaml`:

```yaml
raw_data_root: "D:/archive/FaceForensics++_C23"

categories:
  real:
    - original
  fake:
    - Deepfakes
    - Face2Face
    - FaceShifter
    - FaceSwap
    - NeuralTextures
    - DeepFakeDetection
```

### Updating paths for different systems/teammates
If a teammate stores the raw data on a different drive letter or directory (e.g., `C:/Datasets/ff_c23` or `/mnt/data/FaceForensics++_C23`), update the `raw_data_root` value in `eval/config/data_paths.yaml` accordingly.

---

## 5. Stratified Subset Generation (`eval/scripts/make_subset.py`)

To allow fast local evaluation without copying tens of GBs, `eval/scripts/make_subset.py` creates a balanced, stratified subset under `eval/data/video_subset/`.

> [!NOTE]
> Videos staged into `eval/data/` are automatically ignored by Git (configured via `.gitignore`) to prevent accidental commits of media assets.

### How the Script Works
1. Reads `raw_data_root` and subfolder mappings from `eval/config/data_paths.yaml`.
2. Samples $N_{\text{real}}$ videos from `original/`.
3. Samples $N_{\text{fake}}$ videos evenly across all 6 fake subfolders ($N_{\text{fake}} / 6$ per subfolder).
4. Copies (via `shutil.copy2`) the selected files into:
   - `eval/data/video_subset/real/`
   - `eval/data/video_subset/fake/` (fake filenames are prefixed with their algorithm name, e.g., `Face2Face_000_003.mp4`, to prevent naming collisions).

### Command Usage & Changing $N$

Default run ($150$ real, $150$ fake evenly split across 6 fake algorithms):
```bash
python eval/scripts/make_subset.py
```

Changing sample counts $N$ (e.g., $300$ real, $300$ fake):
```bash
python eval/scripts/make_subset.py --n-real 300 --n-fake 300
```

Using custom random seed or cleaning output directory:
```bash
python eval/scripts/make_subset.py --n-real 100 --n-fake 100 --seed 123 --clean
```

### CLI Arguments Summary
| Argument | Description | Default |
| :--- | :--- | :--- |
| `--config` | Path to `data_paths.yaml` configuration file | `eval/config/data_paths.yaml` |
| `--output-dir` | Directory where staged video subset will be saved | `eval/data/video_subset` |
| `--n-real` | Total number of real videos to sample | `150` |
| `--n-fake` | Total number of fake videos to sample (split evenly across 6 algorithms) | `150` |
| `--seed` | Random seed for sampling reproducibility | `42` |
| `--clean` | Remove existing output directory before building subset | `False` |

---

# Cross-Dataset Video Generalization Study & In-the-Wild Tracking

This section logs access status, licenses, staging policies, and evaluation guidelines for the **Video Deepfake Cross-Dataset Generalization Study** (evaluating the EfficientNet video detector trained on FaceForensics++ against unseen out-of-domain benchmarks and in-the-wild distributions).

## 1. Datasets Overview, Access Status & Licensing

| Dataset | Split Protocol | License | Access Status | Measured in Matrix? |
|:---|:---|:---|:---|:---|
| **FF++ / DF40 (Seen)** | Identity & source disjoint | Academic / Non-commercial | Obtained (local subset) | **MEASURED** (N=439) |
| **DF40 LOMO — `wav2lip` holdout** | Leave-one-method-out (unseen generator) | Academic / Non-commercial | Obtained (held-out split) | **MEASURED** (N=473) |
| **DF40 LOMO — `uniface` holdout** | Leave-one-method-out (unseen generator) | Academic / Non-commercial | Obtained (held-out split) | **MEASURED** (N=312) |
| **Celeb-DF v2** | Identity & source disjoint (`manifest_celeb_df_v2.csv`) | Non-commercial research only | Not obtained locally | **UNOBTAINED** (flagged, not filled in) |
| **Wild Deepfake** | Source disjoint (`manifest_wild_deepfake.csv`) | Research only | Not obtained locally | **UNOBTAINED** (flagged, not filled in) |
| **Deepfake-Eval-2024** | In-the-wild 2024 (`manifest_deepfake_eval_2024.csv`) | CC-BY-NC / Research | Not obtained locally | **UNOBTAINED** (flagged, not filled in) |

> **Audio Corpus Note:** **DeepSpeak v2** (restricted research license) has an access request submitted (`PENDING_ACCESS_CONFIRMATION`) for co-study of cross-modal audio generalization and is tracked separately from the video generalization matrix.

**Upstream Reference Sources:**
- **Celeb-DF v2:** [GitHub / Academic Request](https://github.com/yuezunli/celeb-deepfakeforensics) (590 original, 5,639 fake)
- **Wild Deepfake:** [GitHub / Academic Mirrors](https://github.com/deepfakeinthewild/wild-deepfake) (707 real, 6,526 fake sequences)
- **DF40:** Formal academic request to authors / Lab portal (40 manipulation techniques)
- **Deepfake-Eval-2024:** Public benchmark repo / Hugging Face mirror (2024 synthetic pipelines)

---

## 2. Access Request Tracking (Day 1 Submissions)

### DF40 Benchmark
- **Target**: DF40 (Comprehensive 40-method Deepfake Benchmark).
- **Application Date**: Day 1.
- **Access Status**: `PENDING_INSTITUTIONAL_APPROVAL` (Request submitted via academic institutional email).
- **Evaluation Strategy while Pending**: Execute study on immediately available sets (Celeb-DF v2, Wild Deepfake, Deepfake-Eval-2024, FF++ test baseline); integrate DF40 leave-one-method-out splits immediately upon credential grant.

### DeepSpeak v2 Benchmark
- **Target**: DeepSpeak v2 (Speech / Acoustic Synthesis Evaluation Corpus).
- **Application Date**: Day 1.
- **Access Status**: `PENDING_ACCESS_CONFIRMATION` (Request submitted to dataset custodians).
- **Usage Context**: Co-study cross-modal audio generalization with video deepfakes.

---

## 3. Generalization Study Protocol & Split Isolation

To ensure court-admissible rigor and scientifically valid evaluation:

1. **Strict Identity & Source Video Separation**:
   - No individual person / identity present in the training set (FaceForensics++) may appear in any test split.
   - For datasets derived from public celebrities (e.g., Celeb-DF v2), video sources are cross-referenced against FF++ source YouTube IDs to strictly eliminate source video leakage.
2. **Leave-One-Method-Out (LOMO) Strategy for DF40**:
   - Systematic leave-one-method-out evaluation holds out entire generator architectures / manipulation algorithms from the training/tuning candidate sets to quantify zero-shot transfer to unseen deepfake technologies.
3. **Target Metrics**:
   - **ROC-AUC**: Overall classification separability across all decision thresholds.
   - **Detection Rate at fixed 1% False-Alarm Rate ($TPR @ FPR = 0.01$)**: The operational standard for enterprise & surveillance SIEM security (ensuring 99% authentic pass-through without nuisance alerts).
4. **Model Checkpoint Progression**:
   - Baseline checkpoint: `efficientnet_b0_ffpp_ckpt_ep10.pth` (Epoch 10 FF++ baseline).
   - Fine-tuned checkpoint: `efficientnet_b0_ffpp_finetuned.pth` (AEGIS fine-tuned weights).
   - Progressively evaluated on both seen and unseen datasets to compile the **Generalization Matrix**.


---

---

# Audio Dataset — ASVspoof 2019 Logical Access (LA)

This section describes the staging workflow for the **ASVspoof 2019 Logical Access (LA)** audio dataset used for evaluating the **AASIST** voice-spoofing (countermeasure) detector within the AEGIS evaluation suite.

> [!IMPORTANT]
> Only the **Logical Access (LA)** partition is used.  The Physical Access (PA) partition covers a different attack category (replay attacks in physical environments) and is **not** used by AASIST.  Do not mix up the two partitions.

---

## 1. Dataset Source

- **Official source**: [datashare.ed.ac.uk](https://datashare.ed.ac.uk/handle/10283/3336) — University of Edinburgh DataShare.
- **Direct item link**: `https://datashare.ed.ac.uk/items/31074a11-b6f6-4e92-a4ad-07093f8c0c45`
- **Challenge context**: ASVspoof 2019 (anti-spoofing challenge), used as the standard benchmark for speaker liveness / voice anti-spoofing research.

---

## 2. Manual Download & Extraction Instructions

> [!NOTE]
> Do **not** write or run automated script downloads inside this repository.  Raw data is downloaded manually.

1. Navigate to the dataset item page:
   `https://datashare.ed.ac.uk/items/31074a11-b6f6-4e92-a4ad-07093f8c0c45`
2. Download **`LA.zip` only** — this is the Logical Access partition.
   - Do **not** download `PA.zip` (Physical Access) — it is a different attack category not used here.
3. Extract `LA.zip` to a location **outside** the repository (e.g., `D:\LA\`).
   The extracted structure will be `D:/LA/LA/` with the subdirectories listed below.

---

## 3. Storage Policy (Raw Data vs. Local Subset)

> [!IMPORTANT]
> **Raw extracted data MUST live OUTSIDE the repository.**
> The full LA dataset is several GB in size and must **never** be copied or committed into `eval/data/` or any other git-tracked directory.

`eval/data/` is already covered by `.gitignore` — no additional configuration is needed.

---

## 4. Folder Structure (as staged at `D:/LA/LA/`)

```
D:/LA/LA/
  ASVspoof2019_LA_train/
    flac/              ← training utterances (.flac files)
    LICENSE.txt
  ASVspoof2019_LA_dev/
    flac/              ← development utterances
    LICENSE.txt
  ASVspoof2019_LA_eval/
    flac/              ← evaluation utterances  ← used for subset sampling
    LICENSE.txt
  ASVspoof2019_LA_cm_protocols/   ← CM (countermeasure) protocol files — USED
    ASVspoof2019.LA.cm.train.trn.txt
    ASVspoof2019.LA.cm.dev.trl.txt
    ASVspoof2019.LA.cm.eval.trl.txt
  ASVspoof2019_LA_asv_protocols/  ← ASV (speaker verification) — IGNORED
  ASVspoof2019_LA_asv_scores/     ← ASV scores — IGNORED
  README.LA.txt
```

### CM vs. ASV protocols — why only CM is used

| Protocol type | Task | Files used here? |
|:---|:---|:---|
| **CM** (countermeasure) | Spoof/bonafide detection — is the speaker real? | ✅ Yes |
| **ASV** (speaker verification) | Is this the right speaker? | ❌ No — different task |

AASIST is a countermeasure model trained to classify utterances as **bonafide** (genuine human speech) or **spoof** (synthesised / voice-converted).  Only the CM protocol files are needed.

### Protocol file format

Each CM protocol file is whitespace-separated with 5 columns:

```
<speaker_id>  <filename>  -  <attack_type>  <label>
```

| Column | Example | Notes |
|:---|:---|:---|
| `speaker_id` | `LA_0039` | Speaker identifier |
| `filename` | `LA_E_2834763` | Bare filename stem (no extension) |
| `-` | `-` | Fixed placeholder |
| `attack_type` | `A11`, `A14`, … or `-` | Synthesis/VC system ID; `-` for bonafide |
| `label` | `spoof` / `bonafide` | Ground-truth CM label |

The corresponding audio file lives at:
`{split_dir}/flac/{filename}.flac`

---

## 5. Configuring Data Paths (`eval/config/data_paths.yaml`)

The `audio:` section in `eval/config/data_paths.yaml` references the raw data location:

```yaml
audio:
  raw_data_root: "D:/LA/LA"
  protocol_dir: "ASVspoof2019_LA_cm_protocols"
  audio_subdir: "flac"
  splits:
    train: "ASVspoof2019_LA_train"
    dev:   "ASVspoof2019_LA_dev"
    eval:  "ASVspoof2019_LA_eval"
  protocol_files:
    train: "ASVspoof2019.LA.cm.train.trn.txt"
    dev:   "ASVspoof2019.LA.cm.dev.trl.txt"
    eval:  "ASVspoof2019.LA.cm.eval.trl.txt"
```

If the raw data is on a different path (different machine or drive), update `raw_data_root` accordingly — no other changes are needed.

---

## 6. Stratified Subset Generation (`eval/scripts/make_audio_subset.py`)

To allow fast local evaluation without requiring access to the full dataset,
`eval/scripts/make_audio_subset.py` creates a balanced subset under `eval/data/audio_subset/`.

> [!NOTE]
> Files staged into `eval/data/` are automatically ignored by Git to prevent accidental commits.

### How the Script Works

1. Reads the `audio:` config block from `eval/config/data_paths.yaml`.
2. Parses the selected split's CM protocol file to get `filename → label` mappings.
3. Performs **stratified random sampling**: $N_{\text{real}}$ bonafide + $N_{\text{fake}}$ spoof utterances.
4. Copies (via `shutil.copy2`) selected `.flac` files into:
   - `eval/data/audio_subset/real/`  ← bonafide
   - `eval/data/audio_subset/fake/`  ← spoof

### Command Usage & Changing $N$

Default run — 150 bonafide + 150 spoof from the **eval** split:
```bash
python eval/scripts/make_audio_subset.py
```

Use the **dev** split instead:
```bash
python eval/scripts/make_audio_subset.py --split dev
```

Change sample counts (e.g., 300 real + 300 fake):
```bash
python eval/scripts/make_audio_subset.py --n-real 300 --n-fake 300
```

Custom seed and clean rebuild:
```bash
python eval/scripts/make_audio_subset.py --n-real 100 --n-fake 100 --seed 123 --clean
```

### CLI Arguments Summary

| Argument | Description | Default |
|:---|:---|:---|
| `--config` | Path to `data_paths.yaml` configuration file | `eval/config/data_paths.yaml` |
| `--output-dir` | Directory where staged audio subset will be saved | `eval/data/audio_subset` |
| `--split` | Dataset split to sample from (`train`, `dev`, `eval`) | `eval` |
| `--n-real` | Number of bonafide utterances to include | `150` |
| `--n-fake` | Number of spoof utterances to include | `150` |
| `--seed` | Random seed for sampling reproducibility | `42` |
| `--clean` | Remove existing output directory before building subset | `False` |


---

# Cross-Dataset Video Generalization Study & In-the-Wild Tracking

This section logs access status, licenses, staging policies, and evaluation guidelines for the **Video Deepfake Cross-Dataset Generalization Study** (evaluating the EfficientNet video detector trained on FaceForensics++ against unseen out-of-domain benchmarks and in-the-wild distributions).

## 1. Datasets Overview, Access Status & Licensing

| Dataset | Split Protocol | License | Access Status | Measured in Matrix? |
|:---|:---|:---|:---|:---|
| **FF++ / DF40 (Seen)** | Identity & source disjoint | Academic / Non-commercial | Obtained (local subset) | **MEASURED** (N=439) |
| **DF40 LOMO — `wav2lip` holdout** | Leave-one-method-out (unseen generator) | Academic / Non-commercial | Obtained (held-out split) | **MEASURED** (N=473) |
| **DF40 LOMO — `uniface` holdout** | Leave-one-method-out (unseen generator) | Academic / Non-commercial | Obtained (held-out split) | **MEASURED** (N=312) |
| **Celeb-DF v2** | Identity & source disjoint (`manifest_celeb_df_v2.csv`) | Non-commercial research only | Not obtained locally | **UNOBTAINED** (flagged, not filled in) |
| **Wild Deepfake** | Source disjoint (`manifest_wild_deepfake.csv`) | Research only | Not obtained locally | **UNOBTAINED** (flagged, not filled in) |
| **Deepfake-Eval-2024** | In-the-wild 2024 (`manifest_deepfake_eval_2024.csv`) | CC-BY-NC / Research | Not obtained locally | **UNOBTAINED** (flagged, not filled in) |

> **Audio Corpus Note:** **DeepSpeak v2** (restricted research license) has an access request submitted (`PENDING_ACCESS_CONFIRMATION`) for co-study of cross-modal audio generalization and is tracked separately from the video generalization matrix.

**Upstream Reference Sources:**
- **Celeb-DF v2:** [GitHub / Academic Request](https://github.com/yuezunli/celeb-deepfakeforensics) (590 original, 5,639 fake)
- **Wild Deepfake:** [GitHub / Academic Mirrors](https://github.com/deepfakeinthewild/wild-deepfake) (707 real, 6,526 fake sequences)
- **DF40:** Formal academic request to authors / Lab portal (40 manipulation techniques)
- **Deepfake-Eval-2024:** Public benchmark repo / Hugging Face mirror (2024 synthetic pipelines)

---

## 2. Access Request Tracking (Day 1 Submissions)

### DF40 Benchmark
- **Target**: DF40 (Comprehensive 40-method Deepfake Benchmark).
- **Application Date**: Day 1.
- **Access Status**: PENDING_INSTITUTIONAL_APPROVAL (Request submitted via academic institutional email).
- **Evaluation Strategy while Pending**: Execute study on immediately available sets (Celeb-DF v2, Wild Deepfake, Deepfake-Eval-2024, FF++ test baseline); integrate DF40 leave-one-method-out splits immediately upon credential grant.

### DeepSpeak v2 Benchmark
- **Target**: DeepSpeak v2 (Speech / Acoustic Synthesis Evaluation Corpus).
- **Application Date**: Day 1.
- **Access Status**: PENDING_ACCESS_CONFIRMATION (Request submitted to dataset custodians).
- **Usage Context**: Co-study cross-modal audio generalization with video deepfakes.

---

## 3. Generalization Study Protocol & Split Isolation

To ensure court-admissible rigor and scientifically valid evaluation:

1. **Strict Identity & Source Video Separation**:
   - No individual person / identity present in the training set (FaceForensics++) may appear in any test split.
   - For datasets derived from public celebrities (e.g., Celeb-DF v2), video sources are cross-referenced against FF++ source YouTube IDs to strictly eliminate source video leakage.
2. **Leave-One-Method-Out (LOMO) Strategy for DF40**:
   - Systematic leave-one-method-out evaluation holds out entire generator architectures / manipulation algorithms from the training/tuning candidate sets to quantify zero-shot transfer to unseen deepfake technologies.
3. **Target Metrics**:
   - **ROC-AUC**: Overall classification separability across all decision thresholds.
   - **Detection Rate at fixed 1% False-Alarm Rate ($\text{TPR} @ \text{FAR} = 0.01$)**: The operational standard for enterprise & surveillance SIEM security (ensuring 99% authentic pass-through without nuisance alerts).
4. **Model Checkpoint Progression**:
   - Baseline checkpoint: efficientnet_b0_ffpp_ckpt_ep10.pth (Epoch 10 FF++ baseline).
   - Fine-tuned checkpoint: efficientnet_b0_ffpp_finetuned.pth (AEGIS fine-tuned weights).
   - Progressively evaluated on both seen and unseen datasets to compile the **Generalization Matrix**.
---

# Cross-Dataset Video Generalization Study & In-the-Wild Tracking

This section logs access status, licenses, staging policies, and evaluation guidelines for the **Video Deepfake Cross-Dataset Generalization Study** (evaluating the EfficientNet video detector trained on FaceForensics++ against unseen out-of-domain benchmarks and in-the-wild distributions).

## 1. Datasets Overview, Access Status & Licensing

| Dataset | Split Protocol | License | Access Status | Measured in Matrix? |
|:---|:---|:---|:---|:---|
| **FF++ / DF40 (Seen)** | Identity & source disjoint | Academic / Non-commercial | Obtained (local subset) | **MEASURED** (N=439) |
| **DF40 LOMO — `wav2lip` holdout** | Leave-one-method-out (unseen generator) | Academic / Non-commercial | Obtained (held-out split) | **MEASURED** (N=473) |
| **DF40 LOMO — `uniface` holdout** | Leave-one-method-out (unseen generator) | Academic / Non-commercial | Obtained (held-out split) | **MEASURED** (N=312) |
| **Celeb-DF v2** | Identity & source disjoint (`manifest_celeb_df_v2.csv`) | Non-commercial research only | Not obtained locally | **UNOBTAINED** (flagged, not filled in) |
| **Wild Deepfake** | Source disjoint (`manifest_wild_deepfake.csv`) | Research only | Not obtained locally | **UNOBTAINED** (flagged, not filled in) |
| **Deepfake-Eval-2024** | In-the-wild 2024 (`manifest_deepfake_eval_2024.csv`) | CC-BY-NC / Research | Not obtained locally | **UNOBTAINED** (flagged, not filled in) |

> **Audio Corpus Note:** **DeepSpeak v2** (restricted research license) has an access request submitted (`PENDING_ACCESS_CONFIRMATION`) for co-study of cross-modal audio generalization and is tracked separately from the video generalization matrix.

**Upstream Reference Sources:**
- **Celeb-DF v2:** [GitHub / Academic Request](https://github.com/yuezunli/celeb-deepfakeforensics) (590 original, 5,639 fake)
- **Wild Deepfake:** [GitHub / Academic Mirrors](https://github.com/deepfakeinthewild/wild-deepfake) (707 real, 6,526 fake sequences)
- **DF40:** Formal academic request to authors / Lab portal (40 manipulation techniques)
- **Deepfake-Eval-2024:** Public benchmark repo / Hugging Face mirror (2024 synthetic pipelines)

---

## 2. Access Request Tracking (Day 1 Submissions)

### DF40 Benchmark
- **Target**: DF40 (Comprehensive 40-method Deepfake Benchmark).
- **Application Date**: Day 1.
- **Access Status**: `PENDING_INSTITUTIONAL_APPROVAL` (Request submitted via academic institutional email).
- **Evaluation Strategy while Pending**: Execute study on immediately available sets (Celeb-DF v2, Wild Deepfake, Deepfake-Eval-2024, FF++ test baseline); integrate DF40 leave-one-method-out splits immediately upon credential grant.

### DeepSpeak v2 Benchmark
- **Target**: DeepSpeak v2 (Speech / Acoustic Synthesis Evaluation Corpus).
- **Application Date**: Day 1.
- **Access Status**: `PENDING_ACCESS_CONFIRMATION` (Request submitted to dataset custodians).
- **Usage Context**: Co-study cross-modal audio generalization with video deepfakes.

---

## 3. Generalization Study Protocol & Split Isolation

To ensure court-admissible rigor and scientifically valid evaluation:

1. **Strict Identity & Source Video Separation**:
   - No individual person / identity present in the training set (FaceForensics++) may appear in any test split.
   - For datasets derived from public celebrities (e.g., Celeb-DF v2), video sources are cross-referenced against FF++ source YouTube IDs to strictly eliminate source video leakage.
2. **Leave-One-Method-Out (LOMO) Strategy for DF40**:
   - Systematic leave-one-method-out evaluation holds out entire generator architectures / manipulation algorithms from the training/tuning candidate sets to quantify zero-shot transfer to unseen deepfake technologies.
3. **Target Metrics**:
   - **ROC-AUC**: Overall classification separability across all decision thresholds.
   - **Detection Rate at fixed 1% False-Alarm Rate ($TPR @ FPR = 0.01$)**: The operational standard for enterprise & surveillance SIEM security (ensuring 99% authentic pass-through without nuisance alerts).
4. **Model Checkpoint Progression**:
   - Baseline checkpoint: `efficientnet_b0_ffpp_ckpt_ep10.pth` (Epoch 10 FF++ baseline).
   - Fine-tuned checkpoint: `efficientnet_b0_ffpp_finetuned.pth` (AEGIS fine-tuned weights).
   - Progressively evaluated on both seen and unseen datasets to compile the **Generalization Matrix**.



---

# Task 4 Evaluation Sets (Image, Text, Audio Guardrails)

Evaluation and fine-tuning data are kept **separate**. Following the storage policy above, raw data is downloaded **manually** to a path **outside** the repo and registered under `task4:` in `eval/config/data_paths.yaml`. Staged sets go to `eval/data/` (gitignored).

| Set | Staged to | Source | License / access | Notes |
|---|---|---|---|---|
| Image real vs generated | `eval/data/image_eval/` | OpenFake subset (manual download) | Mixed - **non-commercial subsets exist**; confirm per subset | Whole generators held out of fine-tuning; clean + `jpeg75`/`jpeg50`/`resize0.5` variants |
| Image in-the-wild | `eval/data/image_eval/reddit/` | OpenFake Reddit split | As above | Never used for fine-tuning |
| Text human vs LLM | `eval/data/text_eval/` | Human: CNN/DailyMail (verify license). LLM: freshly generated for this eval | Dataset terms / our own output | short + long, clean + paraphrased |
| Non-speech audio (Task 6) | `eval/data/audio_nonspeech/` | ESC-50 (+ optional music/noise) | ESC-50: CC BY-NC 3.0 | 16 kHz mono; expected verdict `not_applicable` |
| Dubbed clips (Task 6) | `eval/data/edge_cases/dubbed/` | Fill in per clip in `dubbed_meta.csv` | Per clip | Expected: SyncNet confidence down-weighted |

## Workflow
```bash
pip install datasets pillow pyyaml anthropic
python eval/scripts/task4_stage_images.py --list-generators   # then set task4.image.eval_generators
python eval/scripts/task4_stage_images.py
python eval/scripts/task4_stage_text.py                        # needs ANTHROPIC_API_KEY
python eval/scripts/task4_stage_audio.py nonspeech
python eval/scripts/task4_stage_audio.py dubbed                # after adding clips + dubbed_meta.csv
python eval/scripts/task4_validate_eval_sets.py                # writes eval/reports/task4_split_note.md
```
Manifests include `sample_path, modality, true_label` as their first columns, matching `eval/data/eval_manifest.csv`, plus `generator`, `variant`, `parent_id`, `source`, `license`, `sha256`.

---

# Robustness Harness Data (Week 10 Cyber Task 2)

Staged by hand on 2026-11-18 for `python -m eval.robustness.harness` (outputs in `eval/reports/robustness/`). All files live
under the gitignored `eval/data/robustness/` and are used for evaluation only, never for training or redistribution.

| Set | Local path | Source | Selection | Notes |
|---|---|---|---|---|
| Images, real vs AI | `eval/data/robustness/images/` + `image_manifest.json` | Hugging Face `Hemg/AI-Generated-vs-Real-Images-Datasets` (ungated; `AiArtData/` = AI, `RealArt/` = real) | 100 + 100, `random.Random(1116)` over files of 30 KB–2 MB | Web-scraped AI art vs real photos/art: no per-image license, labels are the uploader's. OpenFake (the Task 4 source) is manual/gated, so it was not used here. |
| Text, human vs GPT-4 (+ GPT-4 paraphrase) | `eval/data/robustness/text/test_ood_set_gpt*.csv` | Hugging Face `yaful/MAGE` (`test_ood_set_gpt.csv`, `test_ood_set_gpt_para.csv`), same source as `detectors/text-detector/eval/build_interim_textset.py` | 60 per class (human / gpt4 / gpt4_para), 80–450 words, seed 1116 | MAGE labels: `1` = human, `0` = machine; the harness maps them to AEGIS `1` = synthetic. |

---

# Hard-Negative Fine-Tuning Pools (Month 4 Task 7)

Leakage-free fine-tuning pools under `eval/data/hardneg/` (gitignored; configured in `hardneg:` inside `eval/config/data_paths.yaml`) targeting the three Month 3 detector failure regimes while keeping all Month 3 evaluation sets strictly **read-only**.

## 1. Month 3 Failure Targets

| Modality | Staged Pool | Month 3 Failure Baseline | Hard-Negative Pool Composition |
|---|---|---|---|
| **Video** | `eval/data/hardneg/video/` | Held-out `wav2lip` recall **25.6%** (AUC 0.7239); low-light authentic FAR **85.7%** (6/7 dark clips flagged fake); short-clip degradation (`0.8s–4.0s`) | Identity/source-disjoint `wav2lip` samples + low-light real/fake (`lum ∈ [15, 45]`) + short-clip real/fake (`1.0s, 2.0s, 3.0s`) |
| **Image** | `eval/data/hardneg/image/` | Web-sourced AI art detection **38%** (AUC 0.743); JPEG Q25 **61% evasion**, Q60 **24% evasion** | Web-sourced & OpenFake-train fakes + matched real photos with **symmetric JPEG recompression** (`Q ∈ {30, 45, 65}`) |
| **Text** | `eval/data/hardneg/text/` | OOD MAGE human text **27% FPR** at $P \ge 0.5$ | OOD human writing across 7+ genres (`academic`, `technical`, `legal_policy`, `news`, `forum_qa`, `reviews`, `creative`) + non-native (`non_native_esl`) human writing + generator-disjoint AI counterbalance |

## 2. Sources & Licenses

All raw corpora reside **outside Git** per `docs/data_governance.md` (`DG-09`, `DG-10`). Commercial deployment must exclude non-commercial subsets listed below.

| Modality | Source Corpus | External Path Key (`data_paths.yaml`) | License / Terms | Commercial Eligible? | Notes |
|---|---|---|---|---|---|
| **Video** | DF40 `wav2lip` train partition | `hardneg.video.sources.df40_wav2lip_root` | DF40 Academic / Non-Commercial Institutional Agreement | **No** | Identity-isolated from DF40 held-out eval (`manifest_df40_lomo.csv`). See §3 LOMO disclosure. |
| **Video** | FaceForensics++ (c23) train split (`original` + fake methods) | `hardneg.video.sources.ffpp_c23_root` | FaceForensics++ Custom Non-Commercial Research License (TUM) | **No** | Source for eval-disjoint low-light and short-clip hard negatives (`000..099` train IDs only; `100+` test IDs blocked). |
| **Video** | Celeb-DF v2 / Wild Deepfake (optional extra real/fake) | `hardneg.video.sources.{celeb_df_v2_root, wild_deepfake_root}` | Non-Commercial Research Only | **No** | Filtered against `manifest_celeb_df_v2.csv` and `manifest_wild_deepfake.csv` by dual identity + source ID. |
| **Image** | OpenFake train split (non-eval generators) | `hardneg.image.sources.openfake_train_root` | Mixed per-generator / OpenFake terms (non-commercial subsets exist) | **Conditional (audit per subset)** | Generators listed in `task4.image.eval_generators` and `eval/data/image_eval/manifest.csv` are strictly excluded. |
| **Image** | Web-sourced AI fakes + real photos (separate from `Hemg/...` eval split) | `hardneg.image.sources.web_hardneg_root` | Mixed per-source web terms (research only) | **No / Audit per subset** | Filtered against `eval/data/robustness/image_manifest.json` by exact SHA-256 and 64-bit dHash ($\le 6$). |
| **Image** | Matched real photos (RAISE / Unsplash / CC0 / OpenFake-real) | `hardneg.image.sources.matched_real_root` | CC0 / Permissive / Research photography | **Yes (for CC0 subsets)** | Matched 1:1 with fakes and JPEG-recompressed identically (`Q30/45/65`) to prevent compression shortcuts. |
| **Text** | Multi-genre OOD human corpora (academic, legal/policy, technical, news, reviews, forum) | `hardneg.text.sources.human_ood_genres_root` | Per-corpus terms (CC-BY / Apache-2.0 / Research; verify publisher terms) | **Conditional** | Minimum 40 words enforced (matches `desklib` length gate); score-guided prioritization when `candidate_scores_csv` is supplied. |
| **Text** | Non-native English (ESL/L2) human writing (e.g., ELLIPSE / TOEFL11 / EF-CAMDAT) | `hardneg.text.sources.non_native_esl_root` | Academic / Educational Research License (CC-BY-NC / ETS terms) | **No (verify per corpus)** | Directly reduces false positives on L2 English writers. |
| **Text** | `yaful/MAGE` train split (optional AI counterbalance) | `hardneg.text.sources.mage_train_root` | MIT / Academic Research Benchmark | **Conditional** | `gpt-4`, `gpt-paraphraser`, and `claude-sonnet-4-6` are blocked; MAGE `label=1` (human) / `0` (machine) normalized to AEGIS `0`/`1`. |

## 3. Split & Leakage Prevention Protocol (6-Axis Audit)

1. **Identity Isolation (Dual-ID Extraction)**: Both target and source subject IDs are extracted from swap/reenactment filenames (e.g., FF++ `000_003.mp4` yields both `ffpp_id_000` and `ffpp_id_003`) so reverse-swap leaks cannot enter training or cross `train`/`val`.
2. **Source & Parent Grouping (Union-Find)**: Derived samples (e.g., clean image + `jpeg30`/`jpeg45`/`jpeg65`, or clean video + `low_light`/`short_clip`) share `parent_id`/`source_id` and are placed in the **same** `train` or `val` split.
3. **Generator Isolation & `wav2lip` LOMO Disclosure**: All `task4.image.eval_generators`, `claude-sonnet-4-6`, `gpt-4`, `gpt-paraphraser`, `uniface`, and `VQGAN` are hard-blocked. Because `wav2lip` was held out in Month 3 DF40 LOMO Fold 2 (`25.6%` recall), staging `wav2lip` into `hardneg/video` requires strict identity/source isolation and transitions `wav2lip` from *unseen* to *seen*; post-fine-tuning zero-shot lip-sync generalization must be measured on a separate held-out lip-sync generator (e.g., `VideoReTalking`, `Hallo`, or `EchoMimic`).
4. **Exact SHA-256 Deduplication**: Every staged item is checked against Month 3 eval SHA-256s and between internal `train` and `val` splits.
5. **Near-Duplicate Detection**: Image and video frames are checked by 64-bit `dHash` (Hamming distance $\le 6$); text is checked by NFKC-normalized SHA-256, 80-character normalized prefix hash, and 5-word shingle Jaccard similarity ($\ge 0.50$).
6. **Read-Only Eval Immutability & Fail-Closed Staging**: `curate_hardneg.py` hashes all inspected Month 3 eval files before and after execution, refuses to fabricate synthetic training data when external raw roots are missing (`MissingRawDataError`), and exits non-zero on any violation.

## 4. Staged Output Layout & Trainer Compatibility

```text
eval/data/hardneg/
  split_notes.md               # Generated split summary + 6-axis leakage proof
  audit_report.json            # Machine-readable audit payload
  video/
    labels.csv                 # Full clip pool (path, label, method, video_id, sample_path, true_label, ...)
    train.csv                  # Clip-level train split
    val.csv                    # Clip-level val split
    frames_labels.csv          # Extracted 256x256 PNG frame pool (1.3x crop parity via shared/video_preprocessing.py)
    frames_train.csv           # Directly compatible with detectors/video-classifier/finetune_efficientnet_df40.py
    frames_val.csv
    {train,val}/{real,fake}/
    frames/{train,val}/{real,fake}/
  image/
    labels.csv
    train_labels.csv
    val_labels.csv
    train/{real,fake}/         # Compatible with detectors/image/finetune.py --data-dir
    val/{real,fake}/
  text/
    labels.jsonl
    train.jsonl                # Compatible with detectors/text-detector/finetune_desklib.py --train_file
    val.jsonl                  # Compatible with detectors/text-detector/finetune_desklib.py --eval_file
```

## 5. CLI Workflow

```bash
# 1. Read-only audit of Month 3 eval inventory & raw source availability (writes eval/reports/hardneg_split_note.md)
python eval/scripts/curate_hardneg.py --audit-eval-only

# 2. Curate all three pools once external raw datasets are mounted (fail-closed if missing)
python eval/scripts/curate_hardneg.py --modality all --clean

# 3. Independently validate any staged pool under eval/data/hardneg/
python eval/scripts/validate_hardneg_pools.py --modality all
```

