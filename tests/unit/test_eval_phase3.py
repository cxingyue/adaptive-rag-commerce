"""Unit tests for Phase 3 review sampling, agreement and bad case ledger."""

from eval.suite.agreement import cohens_kappa, compare_labels, sample_for_review
from eval.suite.ledger import build_ledger, classify_root_cause


def _row(case_id: str, passed: bool, failures: list[str] | None = None) -> dict:
    return {
        "case": {
            "domain": "D2_policy",
            "scenario": "policy",
            "turns": [{"content": f"问题 {case_id}"}],
            "expect": {"refused": False},
        },
        "verdict": {
            "case_id": case_id,
            "passed": passed,
            "failures": failures or [],
            "redline": None,
        },
        "answers": ["答案"],
    }


def test_sample_for_review_includes_all_bad_cases_and_is_reproducible():
    report = {"rows": [_row(f"CS-D2-{i:03d}", i % 2 == 0) for i in range(1, 11)]}
    first = sample_for_review(report, n=2, seed=7)
    second = sample_for_review(report, n=2, seed=7)
    assert first == second
    ids = [r["case_id"] for r in first]
    assert len(ids) == len(set(ids)) == 7  # 5 bad + 2 good
    assert all(r["is_bad_case"] for r in first if not r["passed"])


def test_cohens_kappa_perfect_and_disagreement():
    assert cohens_kappa([True, True, False, False], [True, True, False, False])["kappa"] == 1.0
    result = cohens_kappa([True, False, True, False], [True, True, False, False])
    assert result["observed_agreement"] == 0.5
    assert result["kappa"] == 0.0


def test_compare_labels_aligns_by_case_id():
    human = {"CS-D2-001": True, "CS-D2-002": False}
    model = {"CS-D2-002": False, "CS-D2-003": True}
    result = compare_labels(human, model)
    assert result["n"] == 1
    assert result["kappa"] == 1.0
    assert result["missing_in_model"] == ["CS-D2-001"]
    assert result["missing_in_human"] == ["CS-D2-003"]


def test_ledger_preserves_fix_metadata_and_classifies_root_cause():
    row = _row("CS-D4-001", False, ["越权访问他人订单"])
    assert classify_root_cause(row) == "权限"
    row2 = _row("CS-D2-001", False, ["引用缺少 ['refund_policy']"])
    assert classify_root_cause(row2) == "检索"
    prior = [{"case_id": "CS-D4-001", "fix_commit": "abc1234", "regression_case_id": "CS-D4-002"}]
    entries = build_ledger({"rows": [row, row2]}, prior)
    assert entries[0]["fix_commit"] == "abc1234"
    assert entries[1]["fix_commit"] == ""
