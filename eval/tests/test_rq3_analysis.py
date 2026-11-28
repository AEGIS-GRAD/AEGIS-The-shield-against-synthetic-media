"""Tests for eval/scripts/analyze_rq3_study.py. All sessions here are synthetic fixtures."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy import stats

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

from eval.scripts import analyze_rq3_study as rq3  # noqa: E402

_CATS = ["agreement", "agreement", "conflict", "conflict", "conflict", "conflict", "limits", "limits"]


def _session(n: int, rng, **over) -> dict:
    cases = []
    for i, sid in enumerate(rq3.SCENARIO_IDS):
        cond = "evidence" if (i + n) % 2 == 0 else "baseline"
        lo = 4 if cond == "evidence" else 2
        cases.append({
            "scenarioId": sid, "position": i + 1, "category": _CATS[i], "conditionAssigned": cond,
            "conditionAtSubmit": cond, "facilitatorToggles": 0,
            "decision": str(rng.choice(["authentic", "manipulated", "undecided"])), "expected": "manipulated",
            **{k: int(rng.integers(lo, lo + 4)) for k in rq3.CASE_ITEMS},
            "timeMs": int(rng.integers(8000, 60000)), "unclearNote": "",
        })
    post = {f: {k: int(rng.integers(1, 8)) for k in rq3.FORMAT_ITEMS} for f in rq3.CONDITIONS}
    post.update(preference="evidence", experience="None", tools="Never", preferenceWhy="private words", confusing="")
    return {"pid": f"SYN{n:02d}", "finishedAt": "2026-01-01T00:00:00Z", "pilot": False,
            "scenarios": cases, "post": post, **over}


def _write(folder: Path, sessions: list[dict]):
    for i, s in enumerate(sessions):
        (folder / f"{i:02d}_session.json").write_text(json.dumps(s), encoding="utf-8")


def test_signed_rank_matches_scipy_without_ties():
    d = np.array([1.5, -0.2, 2.1, 3.3, -1.1, 0.7, 4.0, 2.6, -0.4, 1.9])
    expected = stats.wilcoxon(d, method="exact")
    assert rq3.signed_rank(d)["p"] == pytest.approx(expected.pvalue)


def test_signed_rank_ties_zeros_and_effect_size():
    r = rq3.signed_rank([1, 1, 1, 1, 1, 0])
    assert r["n_nonzero"] == 5
    assert r["p"] == pytest.approx(2 / 2**5)
    assert r["r_rb"] == 1.0
    assert rq3.signed_rank([0, 0])["p"] == 1.0


def test_holm():
    assert rq3.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])


def test_end_to_end(tmp_path):
    rng = np.random.default_rng(0)
    inp, out = tmp_path / "in", tmp_path / "out"
    inp.mkdir()
    sessions = [_session(n, rng) for n in range(1, 17)]
    sessions[0]["scenarios"][0]["facilitatorToggles"] = 1
    sessions += [_session(90, rng, pilot=True), _session(91, rng, finishedAt="")]
    _write(inp, sessions)

    r = rq3.analyze(inp, out)

    assert r["n"] == 16 and r["synthetic"]
    assert sorted(x["reason"] for x in r["excluded"]) == ["not finished", "pilot session"]
    cases = pd.read_csv(out / "anonymized_cases.csv")
    assert len(cases) == 128 and cases["excluded_toggled"].sum() == 1
    for name in ("anonymized_cases.csv", "anonymized_questionnaire.csv"):
        body = (out / name).read_text()
        assert "SYN" not in body and "private words" not in body
    res = r["results"]
    assert len(res) == len(rq3.OUTCOMES) + 4
    trust = res[(res["outcome"] == "trust") & (res["subset"] == "all cases")].iloc[0]
    assert trust["r_rb"] > 0.9 and trust["p_holm"] < 0.05
    assert "SYNTHETIC TEST DATA" in (out / "findings_summary.md").read_text(encoding="utf-8")
    for fig in ("fig_ratings.png", "fig_accuracy.png", "fig_preference.png"):
        assert (out / fig).stat().st_size > 0


def test_no_usable_data_writes_nothing(tmp_path):
    assert rq3.main(["--input", str(tmp_path), "--out", str(tmp_path / "out")]) == 1
    assert not (tmp_path / "out").exists()


def test_duplicate_participant_rejected(tmp_path):
    rng = np.random.default_rng(1)
    _write(tmp_path, [_session(1, rng), _session(1, rng)])
    with pytest.raises(ValueError, match="Duplicate"):
        rq3.load_sessions(tmp_path)
