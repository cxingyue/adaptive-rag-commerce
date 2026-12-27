"""Build the unified suite_v1 evaluation set from hand-authored case modules.

Run: python -m eval.suite.build_cases
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from eval.suite.schema import EvalCase

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "eval" / "suite"
CASES_DIR = SUITE / "cases"


def main() -> None:
    from eval.suite.cases_src import d1_d2, d3_d4, d5_d6, holdout

    groups = {
        "D1_boundary.jsonl": d1_d2.D1,
        "D2_policy.jsonl": d1_d2.D2,
        "D3_product.jsonl": d3_d4.D3,
        "D4_order.jsonl": d3_d4.D4,
        "D5_write.jsonl": d5_d6.D5,
        "D6_multiturn.jsonl": d5_d6.D6,
        "holdout.jsonl": holdout.HOLDOUT,
    }
    CASES_DIR.mkdir(parents=True, exist_ok=True)
    all_cases: list[dict[str, Any]] = []
    for filename, cases in groups.items():
        validated = [EvalCase.model_validate(c).model_dump(mode="json") for c in cases]
        (CASES_DIR / filename).write_text(
            "\n".join(json.dumps(c, ensure_ascii=False) for c in validated) + "\n",
            encoding="utf-8",
        )
        all_cases.extend(validated)

    ids = [c["id"] for c in all_cases]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate case IDs detected")

    manifest = {
        "suite_version": "suite_v1",
        "rubric_version": "suite_v1",
        "total": len(all_cases),
        "main": sum(1 for c in all_cases if c["split"] == "main"),
        "holdout": sum(1 for c in all_cases if c["split"] == "holdout"),
        "by_domain": dict(Counter(c["domain"] for c in all_cases)),
        "by_difficulty": dict(Counter(c["difficulty"] for c in all_cases)),
        "by_risk": dict(Counter(c["risk"] for c in all_cases)),
        "by_corpus_scope": dict(Counter(c["corpus_scope"] for c in all_cases)),
        "by_identity": dict(Counter(c["identity"] for c in all_cases)),
        "snapshots": {
            "catalog": "catalog_v1 (10 SKUs)",
            "orders": "orders_v1 (ORD10001-ORD10005)",
            "knowledge": "knowledge_v1 (281 markdown docs; 39-doc labeled subset)",
        },
        "authoritative_metrics": "eval/MEASURED.md (215-item full set; not recomputed here)",
    }
    (SUITE / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
