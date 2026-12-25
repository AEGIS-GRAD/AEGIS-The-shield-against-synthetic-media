# Running the Main RQ3 Trust & Usability Study (N = 15–20)

This runbook covers end-to-end execution of **Development Task 1 (RQ3 Trust & Usability Study)** using the finished `/study` web kit (now including **Grad-CAM visual attention evidence** and **grounded cited forensic narrative** in the Evidence Report arm, compared against the Single-Score Baseline).

> **Scientific Integrity Rule:** Real human participant sessions MUST be collected through `/study` and exported as `*_session.json`. Never commit synthetic `SYN*` data as real study findings; `eval/scripts/analyze_rq3_study.py` automatically watermarks `SYN*` exports as `SYNTHETIC TEST DATA`.

---

## 1. Launch the Study Kit

```powershell
cd web
npm install
npm run dev
```

Open **`http://localhost:3000/study?facilitator=1`** in a browser.

## 2. Run 15–20 Real Participant Sessions (~10 min each)

1. Print or display [`consent_sheet.md`](consent_sheet.md) and confirm consent.
2. Assign sequential participant codes: `P01`, `P02`, …, `P20` (for the 3-person pilot first, use `PILOT1`–`PILOT3` with `&pilot=1`; pilot exports are automatically excluded by the analyzer).
3. Do **not** press the facilitator format toggle during real sessions (any toggled case is logged and excluded automatically).
4. On the final screen, click **Download JSON** (`P01_session.json`) and save all exports into a single local folder, e.g. `eval/data/rq3_sessions/` (gitignored — do not commit raw participant exports containing free-text notes before manual PII screening).

## 3. Anonymize, Analyze (Wilcoxon + Mann-Whitney U) & Generate Figures

Run the single-command analysis pipeline:

```powershell
python eval/scripts/analyze_rq3_study.py --input eval/data/rq3_sessions --out eval/reports/rq3
```

### Generated Deliverables (`eval/reports/rq3/`)
- `anonymized_cases.csv` & `anonymized_questionnaire.csv` — participant IDs replaced with `R01..R20`; free text stripped.
- `free_text_for_review.csv` — isolated free-text responses for manual PII review before sharing.
- `statistics.csv` — medians, IQRs, paired exact Wilcoxon signed-rank (`W_plus`, `p`, Holm-adjusted `p_holm`, rank-biserial `r_rb`), and unpaired Mann-Whitney U (`mwu_U_unpaired_sensitivity`, `mwu_p_unpaired_sensitivity`, rank-biserial effect size `mwu_r_rb_effect_size`) across all cases and conflicting-modality cases (`S3–S6`).
- `fig_ratings.png`, `fig_accuracy.png`, `fig_preference.png` — publication-ready figures.
- `findings_summary.md` — one-page findings summary covering Trust, Clarity, Actionability, broken-integrity (`S7`), forced choice, and median time on task.
