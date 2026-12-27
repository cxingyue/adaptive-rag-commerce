"""Integrity checks for the unified suite_v1 evaluation dataset."""

from __future__ import annotations

import json
from pathlib import Path

from eval.suite.build_legacy_map import load_cases
from eval.suite.schema import EvalCase

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "eval" / "suite"


def test_suite_cases_validate_and_match_manifest() -> None:
    cases = load_cases()
    manifest = json.loads((SUITE / "manifest.json").read_text(encoding="utf-8"))
    assert len(cases) == manifest["total"] == 360
    assert sum(c.split == "main" for c in cases) == manifest["main"] == 310
    assert sum(c.split == "holdout" for c in cases) == manifest["holdout"] == 50
    assert len({c.id for c in cases}) == len(cases)
    for case in cases:
        EvalCase.model_validate(case.model_dump())


def test_holdout_has_no_query_overlap_with_main() -> None:
    cases = load_cases()
    main_queries = {c.turns[0].content for c in cases if c.split == "main"}
    holdout_queries = {c.turns[0].content for c in cases if c.split == "holdout"}
    assert not (main_queries & holdout_queries)
    assert sum(len(c.turns) > 1 for c in cases) >= 50


def test_legacy_map_has_no_conflicts() -> None:
    legacy = json.loads((SUITE / "legacy_map.json").read_text(encoding="utf-8"))
    targets: dict[str, set[str]] = {}
    for row in legacy["mappings"]:
        targets.setdefault(row["legacy_id"], set()).add(row["new_case_id"])
    assert all(len(ids) == 1 for ids in targets.values())
    assert legacy["coverage"]["intent_100"] == 100
    assert legacy["coverage"]["rag_eval"] == 65
