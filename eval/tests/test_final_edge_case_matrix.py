
"""Task 4 Pytest Gate: ensures all 7 edge-case weak spots pass with zero unexplained failures."""

from eval.scripts.run_final_edge_case_verification import run_all_edge_cases


def test_all_seven_edge_cases_pass_end_to_end():
    rows = run_all_edge_cases()
    assert len(rows) == 7
    for r in rows:
        assert r["status"] == "PASS", f"{r['case_id']} ({r['edge_case']}) failed: {r}"
        assert r["citations_valid"] is True
        assert r["wording_honest"] is True