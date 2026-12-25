"""
analyze_rq3_study.py — analysis of the RQ3 trust & usability study (docs/rq3_study/).

Reads the JSON exports of the /study page and writes anonymised results, statistics,
figures and a one-page findings summary.

    python eval/scripts/analyze_rq3_study.py --input <folder with *_session.json> --out eval/reports/rq3

Design note: every participant sees BOTH formats, so the evidence-vs-baseline comparisons
are paired and the primary test is the Wilcoxon signed-rank test (as in the study kit).
Mann-Whitney U assumes two independent groups; it is reported in statistics.csv only as an
unpaired sensitivity column and is not used for any conclusion.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy import stats  # noqa: E402

CONDITIONS = ("evidence", "baseline")
LABEL = {"evidence": "Evidence report", "baseline": "Single score"}
COLOR = {"evidence": "#2a78d6", "baseline": "#eb6834"}
MARKER = {"evidence": "o", "baseline": "s"}
SCENARIO_IDS = [f"S{i}" for i in range(1, 9)]
CASE_ITEMS = ("trust", "understand", "confidence")
FORMAT_ITEMS = ("rely", "why", "caution", "easy", "amount", "unsure", "work")
TARGET_N = (15, 20)

# (construct, source, key, short label). "case" = rated after every case, "final" = end questionnaire.
OUTCOMES = [
    ("Trust", "case", "trust", "Trust in the result (per case)"),
    ("Trust", "final", "rely", "Could rely on it"),
    ("Trust", "final", "work", "Comfortable using it at work"),
    ("Clarity", "case", "understand", "Understood why (per case)"),
    ("Clarity", "final", "why", "Helped understand why"),
    ("Clarity", "final", "easy", "Easy to read"),
    ("Clarity", "final", "amount", "Right amount of information"),
    ("Actionability", "case", "confidence", "Confident in decision (per case)"),
    ("Actionability", "final", "caution", "Showed when to be careful"),
    ("Actionability", "final", "unsure", "Helped when signals conflicted"),
    ("Actionability", "case", "correct", "Decision accuracy (0 to 1)"),
]
# One primary outcome per construct. Confirm with the supervisor BEFORE looking at data.
PRIMARY = {"trust", "understand", "unsure"}


# --------------------------------------------------------------------------- loading


def _is_rating(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 7


def exclusion_reason(s: dict) -> str | None:
    """Why a whole session cannot be analysed, or None if it can."""
    if s.get("pilot") or str(s.get("pid", "")).upper().startswith("PILOT"):
        return "pilot session"
    if not s.get("pid"):
        return "no participant code"
    if not s.get("finishedAt"):
        return "not finished"
    cases = s.get("scenarios") or []
    if sorted(c.get("scenarioId", "") for c in cases) != SCENARIO_IDS:
        return "does not contain each of the 8 cases exactly once"
    if any(not _is_rating(c.get(k)) for c in cases for k in CASE_ITEMS):
        return "missing or out-of-range case rating"
    post = s.get("post") or {}
    if any(not _is_rating((post.get(f) or {}).get(k)) for f in CONDITIONS for k in FORMAT_ITEMS):
        return "missing or out-of-range questionnaire rating"
    if post.get("preference") not in CONDITIONS:
        return "no forced choice"
    return None


def load_sessions(folder: Path) -> tuple[list[dict], list[dict]]:
    files = sorted(folder.glob("*.json"))
    included, excluded = [], []
    for f in files:
        try:
            s = json.loads(f.read_text(encoding="utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ValueError(f"{f.name} is not valid JSON: {e}") from e
        reason = exclusion_reason(s)
        if reason:
            excluded.append({"file": f.name, "reason": reason})
        else:
            included.append(s)
    pids = [str(s["pid"]).strip().upper() for s in included]
    dupes = sorted({p for p in pids if pids.count(p) > 1})
    if dupes:
        raise ValueError(f"Duplicate participant codes {dupes}: keep one export per participant.")
    included.sort(key=lambda s: (len(str(s["pid"])), str(s["pid"])))
    return included, excluded


def build_tables(sessions: list[dict]) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Anonymised case and questionnaire tables, plus free text kept apart for manual review."""
    cases, post_rows, text = [], [], []
    for i, s in enumerate(sessions, 1):
        rid = f"R{i:02d}"
        for c in s["scenarios"]:
            toggled = bool(c.get("facilitatorToggles")) or c["conditionAtSubmit"] != c["conditionAssigned"]
            cases.append({
                "participant": rid, "scenario": c["scenarioId"], "category": c["category"],
                "position": c["position"], "condition": c["conditionAssigned"], "excluded_toggled": toggled,
                "decision": c["decision"], "expected": c["expected"],
                "correct": int(c["decision"] == c["expected"]),
                **{k: c[k] for k in CASE_ITEMS}, "time_s": round(c["timeMs"] / 1000, 1),
            })
            if c.get("unclearNote"):
                text.append({"participant": rid, "field": f"unclear_{c['scenarioId']}", "text": c["unclearNote"]})
        p = s["post"]
        post_rows.append({
            "participant": rid, "experience": p.get("experience", ""), "tools": p.get("tools", ""),
            **{f"{f}_{k}": p[f][k] for f in CONDITIONS for k in FORMAT_ITEMS}, "preference": p["preference"],
        })
        for field in ("preferenceWhy", "confusing"):
            if p.get(field):
                text.append({"participant": rid, "field": field, "text": p[field]})
    return pd.DataFrame(cases), pd.DataFrame(post_rows), pd.DataFrame(text, columns=["participant", "field", "text"])


# --------------------------------------------------------------------------- statistics


def signed_rank(diff) -> dict:
    """
    Exact two-sided Wilcoxon signed-rank test, valid with tied ranks (common with Likert data).
    Zero differences are dropped. r_rb is the matched-pairs rank-biserial correlation.
    """
    d = np.round(np.asarray(diff, dtype=float), 9)
    d = d[d != 0]
    if d.size == 0:
        return {"n_nonzero": 0, "W_plus": 0.0, "p": 1.0, "r_rb": 0.0}
    ranks = stats.rankdata(np.abs(d))
    doubled = np.rint(2 * ranks).astype(int)  # midranks become integers
    dist = np.zeros(doubled.sum() + 1)
    dist[0] = 1.0
    for r in doubled:  # each sign is + or - with probability 1/2
        shifted = np.zeros_like(dist)
        shifted[r:] = dist[:-r]
        dist = (dist + shifted) / 2
    w = int(doubled[d > 0].sum())
    p = min(1.0, 2 * min(dist[: w + 1].sum(), dist[w:].sum()))
    w_plus = float(ranks[d > 0].sum())
    return {"n_nonzero": int(d.size), "W_plus": w_plus, "p": float(p), "r_rb": float(2 * w_plus / ranks.sum() - 1)}


def holm(pvalues) -> np.ndarray:
    p = np.asarray(pvalues, dtype=float)
    order = np.argsort(p)
    adj = np.maximum.accumulate((p.size - np.arange(p.size)) * p[order])
    out = np.empty_like(p)
    out[order] = np.minimum(adj, 1.0)
    return out


def paired_values(cases: pd.DataFrame, post: pd.DataFrame, source: str, key: str) -> pd.DataFrame:
    """One row per participant who has a value in both formats."""
    if source == "final":
        wide = post.set_index("participant")[[f"{c}_{key}" for c in CONDITIONS]]
        wide.columns = list(CONDITIONS)
    else:
        used = cases[~cases["excluded_toggled"]]
        wide = used.groupby(["participant", "condition"])[key].mean().unstack()
    return wide.reindex(columns=list(CONDITIONS)).dropna()


def run_tests(cases: pd.DataFrame, post: pd.DataFrame) -> pd.DataFrame:
    rows = []
    conflict = cases[cases["category"] == "conflict"]
    for subset, data in (("all cases", cases), ("conflicting-modality cases", conflict)):
        for construct, source, key, label in OUTCOMES:
            if subset != "all cases" and source == "final":
                continue
            wide = paired_values(data, post, source, key)
            if wide.empty:
                continue
            e, b = wide["evidence"], wide["baseline"]
            mwu = stats.mannwhitneyu(e, b, alternative="two-sided")
            mwu_r_rb = float(2.0 * mwu.statistic / (len(e) * len(b)) - 1.0) if (len(e) * len(b)) > 0 else 0.0
            family = "conflict" if subset != "all cases" else ("primary" if key in PRIMARY else "secondary")
            rows.append({
                "subset": subset, "construct": construct, "outcome": key, "label": label, "family": family,
                "n": len(wide),
                "evidence_median": e.median(), "evidence_q1": e.quantile(0.25), "evidence_q3": e.quantile(0.75),
                "baseline_median": b.median(), "baseline_q1": b.quantile(0.25), "baseline_q3": b.quantile(0.75),
                "evidence_mean": e.mean(), "baseline_mean": b.mean(),
                "median_paired_diff": (e - b).median(),
                **signed_rank(e - b),
                "mwu_U_unpaired_sensitivity": mwu.statistic,
                "mwu_p_unpaired_sensitivity": mwu.pvalue,
                "mwu_r_rb_effect_size": round(mwu_r_rb, 4),
            })
    res = pd.DataFrame(rows)
    res["p_holm"] = res.groupby("family")["p"].transform(lambda s: holm(s.values))
    return res


def scenario_summary(cases: pd.DataFrame) -> pd.DataFrame:
    used = cases[~cases["excluded_toggled"]]
    rows = []
    for sid in SCENARIO_IDS:
        for cond in CONDITIONS:
            g = used[(used["scenario"] == sid) & (used["condition"] == cond)]
            rows.append({
                "scenario": sid, "condition": cond, "n": len(g), "n_correct": int(g["correct"].sum()),
                **{f"n_{d}": int((g["decision"] == d).sum()) for d in ("authentic", "manipulated", "undecided")},
                "median_time_s": g["time_s"].median() if len(g) else np.nan,
            })
    return pd.DataFrame(rows)


def forced_choice(post: pd.DataFrame) -> dict:
    n = len(post)
    k = int((post["preference"] == "evidence").sum())
    test = stats.binomtest(k, n, 0.5)
    ci = test.proportion_ci(method="exact")
    return {"n": n, "evidence": k, "baseline": n - k, "p": test.pvalue, "ci_low": ci.low, "ci_high": ci.high}


# --------------------------------------------------------------------------- figures


def _style(ax, title: str):
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold")
    ax.spines[["top", "right"]].set_visible(False)
    ax.set_axisbelow(True)


def _save(fig, path: Path, synthetic: bool):
    if synthetic:
        fig.text(0.5, 0.5, "SYNTHETIC TEST DATA", ha="center", va="center", fontsize=34, color="gray", alpha=0.3, rotation=25)
    fig.savefig(path, dpi=200, bbox_inches="tight")
    plt.close(fig)


def fig_ratings(res: pd.DataFrame, path: Path, synthetic: bool):
    d = res[(res["subset"] == "all cases") & (res["outcome"] != "correct")].reset_index(drop=True)
    fig, ax = plt.subplots(figsize=(8, 6))
    y = np.arange(len(d))
    for cond, off in zip(CONDITIONS, (-0.17, 0.17)):
        med = d[f"{cond}_median"]
        err = [med - d[f"{cond}_q1"], d[f"{cond}_q3"] - med]
        ax.errorbar(med, y + off, xerr=err, fmt=MARKER[cond], ms=7, lw=2, color=COLOR[cond], label=LABEL[cond])
    ax.set_yticks(y, [f"{r.construct}: {r.label}" for r in d.itertuples()], fontsize=9)
    ax.invert_yaxis()
    ax.set_xlim(0.8, 7.2)
    ax.set_xticks(range(1, 8))
    ax.set_xlabel("Rating (1 = strongly disagree, 7 = strongly agree): median and interquartile range")
    ax.grid(axis="x", color="#e5e5e5")
    _style(ax, "Ratings by result format")
    ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.3, -0.1), ncol=2)
    _save(fig, path, synthetic)


def fig_accuracy(summary: pd.DataFrame, path: Path, synthetic: bool):
    fig, ax = plt.subplots(figsize=(8, 4))
    x = np.arange(len(SCENARIO_IDS))
    for cond, off in zip(CONDITIONS, (-0.2, 0.2)):
        g = summary[summary["condition"] == cond].set_index("scenario").loc[SCENARIO_IDS]
        pct = 100 * g["n_correct"] / g["n"].replace(0, np.nan)
        bars = ax.bar(x + off, pct.fillna(0), 0.37, color=COLOR[cond], label=LABEL[cond], hatch=None if cond == "evidence" else "//", edgecolor="white")
        ax.bar_label(bars, labels=[f"{c}/{n}" for c, n in zip(g["n_correct"], g["n"])], fontsize=7, padding=2)
    kinds = ["agree", "agree", "conflict", "conflict", "conflict", "conflict", "limits", "limits"]
    ax.set_xticks(x, [f"{s}\n{k}" for s, k in zip(SCENARIO_IDS, kinds)])
    ax.set_ylim(0, 110)
    ax.set_ylabel("Decisions matching the expected answer (%)")
    ax.grid(axis="y", color="#e5e5e5")
    _style(ax, "Decision accuracy by case")
    ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, -0.13), ncol=2)
    _save(fig, path, synthetic)


def fig_preference(fc: dict, path: Path, synthetic: bool):
    fig, ax = plt.subplots(figsize=(7, 2.2))
    for i, cond in enumerate(CONDITIONS):
        bar = ax.barh(i, fc[cond], 0.6, color=COLOR[cond])
        ax.bar_label(bar, labels=[f"{fc[cond]} of {fc['n']}"], padding=4, fontsize=9)
    ax.set_yticks([0, 1], [LABEL[c] for c in CONDITIONS])
    ax.invert_yaxis()
    ax.set_xlim(0, fc["n"] * 1.18)
    ax.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(integer=True))
    ax.set_xlabel("Participants")
    _style(ax, "Format chosen for real work")
    _save(fig, path, synthetic)


# --------------------------------------------------------------------------- summary


def _p(p: float) -> str:
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def _peq(p: float) -> str:
    return f"p {'<' if p < 0.001 else '='} {max(p, 0.001):.3f}"


def findings_markdown(res, summary, fc, cases, n_excluded: int, synthetic: bool) -> str:
    n = fc["n"]
    lines = ["# RQ3 findings: evidence report vs single score", ""]
    if synthetic:
        lines += ["**SYNTHETIC TEST DATA. Nothing below is a study result.**", ""]
    lines.append(f"**Sample:** {n} participants analysed, {n_excluded} export(s) excluded, "
                 f"{int(cases['excluded_toggled'].sum())} case(s) dropped for facilitator toggling.")
    if not TARGET_N[0] <= n <= TARGET_N[1]:
        lines.append(f"**Warning:** the planned sample is {TARGET_N[0]} to {TARGET_N[1]} participants; this run has {n}.")
    lines += ["", "**Method:** within-subjects; exact two-sided Wilcoxon signed-rank tests on per-participant values "
              "(primary) plus Mann-Whitney U (`U`, `p_mwu`, rank-biserial `r_mwu`) as unpaired sensitivity; "
              "Holm correction within the primary (marked *), secondary and conflict families. "
              "Effect size r is the rank-biserial correlation (positive favours the evidence report).", "",
              "| Outcome | Evidence median | Score median | r (Wilcoxon) | p (Holm) | U (MWU) | r (MWU) | p (MWU) |",
              "|---|---|---|---|---|---|---|---|"]
    for r in res.itertuples():
        name = f"{r.construct}: {r.label}" + (" *" if r.family == "primary" else "")
        if r.subset != "all cases":
            name = f"Conflict cases only: {r.label}"
        lines.append(
            f"| {name} | {r.evidence_median:.2f} | {r.baseline_median:.2f} | {r.r_rb:+.2f} | {_p(r.p_holm)} "
            f"| {r.mwu_U_unpaired_sensitivity:.1f} | {r.mwu_r_rb_effect_size:+.2f} | {_p(r.mwu_p_unpaired_sensitivity)} |"
        )

    lines += ["", "## Findings"]
    for r in res[res["family"] == "primary"].itertuples():
        if r.p_holm < 0.05:
            direction = "higher for the evidence report" if r.r_rb > 0 else "higher for the single score"
            lines.append(f"- **{r.construct}** ({r.label}): {direction} (r = {r.r_rb:+.2f}, {_peq(r.p_holm)}).")
        else:
            lines.append(f"- **{r.construct}** ({r.label}): no reliable difference detected (r = {r.r_rb:+.2f}, "
                         f"{_peq(r.p_holm)}). This does not show the formats are equal.")
    s7 = summary[summary["scenario"] == "S7"].set_index("condition")
    lines.append("- **Broken-integrity case (S7), chose \"authentic\":** " + "; ".join(
        f"{LABEL[c].lower()} {s7.loc[c, 'n_authentic']} of {s7.loc[c, 'n']}" for c in CONDITIONS)
        + ". Descriptive only; the single score cannot show broken integrity.")
    lines.append(f"- **Forced choice:** {fc['evidence']} of {n} chose the evidence report "
                 f"(95% CI {fc['ci_low']:.0%} to {fc['ci_high']:.0%}; binomial {_peq(fc['p'])}).")
    times = cases[~cases["excluded_toggled"]].groupby("condition")["time_s"].median()
    lines.append("- **Median time per case:** " + "; ".join(
        f"{LABEL[c].lower()} {times[c]:.0f} s" for c in CONDITIONS if c in times) + ".")
    lines += ["", "## Limits",
              "- Small convenience sample; cases and detector outputs are invented, not produced by the detectors.",
              "- Expected answers (especially S5 and S6) are a researcher judgement.",
              "- The evidence view is a study rendering, not the production report page.",
              "", "Figures: `fig_ratings.png`, `fig_accuracy.png`, `fig_preference.png`. Full numbers: `statistics.csv`.", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- main


def analyze(input_dir: Path, out_dir: Path) -> dict:
    sessions, excluded = load_sessions(input_dir)
    if not sessions:
        why = "; ".join(f"{x['file']}: {x['reason']}" for x in excluded) or "no .json files found"
        raise ValueError(f"No analysable sessions in {input_dir} ({why}).")
    synthetic = any(str(s["pid"]).upper().startswith("SYN") for s in sessions)
    cases, post, text = build_tables(sessions)
    res = run_tests(cases, post)
    summary = scenario_summary(cases)
    fc = forced_choice(post)

    out_dir.mkdir(parents=True, exist_ok=True)
    cases.to_csv(out_dir / "anonymized_cases.csv", index=False)
    post.to_csv(out_dir / "anonymized_questionnaire.csv", index=False)
    text.to_csv(out_dir / "free_text_for_review.csv", index=False)
    pd.DataFrame(excluded, columns=["file", "reason"]).to_csv(out_dir / "exclusions.csv", index=False)
    res.to_csv(out_dir / "statistics.csv", index=False)
    summary.to_csv(out_dir / "scenario_summary.csv", index=False)
    fig_ratings(res, out_dir / "fig_ratings.png", synthetic)
    fig_accuracy(summary, out_dir / "fig_accuracy.png", synthetic)
    fig_preference(fc, out_dir / "fig_preference.png", synthetic)
    (out_dir / "findings_summary.md").write_text(
        findings_markdown(res, summary, fc, cases, len(excluded), synthetic), encoding="utf-8")
    return {"n": len(sessions), "excluded": excluded, "results": res, "forced_choice": fc, "synthetic": synthetic}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Analyse RQ3 study exports.")
    ap.add_argument("--input", type=Path, required=True, help="folder containing the *_session.json exports")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "reports" / "rq3")
    args = ap.parse_args(argv)
    try:
        r = analyze(args.input, args.out)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Analysed {r['n']} participants ({len(r['excluded'])} excluded). Outputs in {args.out}")
    print("Check free_text_for_review.csv for names or other identifying details before sharing it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
