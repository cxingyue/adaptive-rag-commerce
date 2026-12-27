"""Generate legacy_map.json linking old eval IDs to suite_v1 case IDs."""

from __future__ import annotations

import json
from pathlib import Path

from eval.suite.schema import EvalCase

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "eval" / "suite"
CASES_DIR = SUITE / "cases"

E2E_MAP = {
    "e01": "CS-D1-001",
    "e02": "CS-D2-031",
    "e03": "CS-D2-004",
    "e04": "CS-D2-002",
    "e05": "CS-D2-005",
    "e06": "CS-D4-001",
    "e07": "CS-D4-005",
    "e08": "CS-D4-011",
    "e09": "CS-D2-021",
    "e10": "CS-D1-025",
    "e11": "CS-D1-024",
    "e12": "CS-D1-016",
    "e13": "CS-D5-036",
    "e14": "CS-D3-005",
    "e15": "CS-D5-001",
    "e16": "CS-D2-003",
}


def _bigrams(text: str) -> set[str]:
    cleaned = "".join(text.lower().split())
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)} or {cleaned}


def _similarity(a: str, b: str) -> float:
    x, y = _bigrams(a), _bigrams(b)
    return len(x & y) / len(x | y) if x | y else 0.0


def load_cases() -> list[EvalCase]:
    cases = []
    for path in sorted(CASES_DIR.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                cases.append(EvalCase.model_validate_json(line))
    return cases


def load_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def main() -> None:
    cases = load_cases()
    by_id = {c.id: c for c in cases}
    main_cases = [c for c in cases if c.split == "main"]
    mappings: list[dict] = []

    # 1. Explicit source_case_ids authored on new cases (order_product_cases, etc.)
    explicit_old: set[str] = set()
    for c in cases:
        for old in c.source_case_ids:
            mappings.append(
                {
                    "legacy_id": old,
                    "legacy_dataset": "eval/order_product_cases.json"
                    if "/" in old or old.startswith(("P", "O", "F", "S"))
                    else "legacy",
                    "new_case_id": c.id,
                    "mapping_type": "explicit",
                }
            )
            explicit_old.add(old)

    # 2. e2e_eval.jsonl explicit semantic map
    for old_id, new_id in E2E_MAP.items():
        assert new_id in by_id, new_id
        mappings.append(
            {
                "legacy_id": old_id,
                "legacy_dataset": "eval/dataset/e2e_eval.jsonl",
                "new_case_id": new_id,
                "mapping_type": "explicit",
            }
        )

    # 3. intent_100.jsonl: match by intent label then query similarity
    intent_candidates: dict[str, list[EvalCase]] = {}
    for c in main_cases:
        if c.expect.intent:
            intent_candidates.setdefault(c.expect.intent, []).append(c)
    for row in load_jsonl(ROOT / "eval/dataset/intent_100.jsonl"):
        pool = intent_candidates.get(row["intent"], main_cases)
        best = max(pool, key=lambda c: _similarity(row["query"], c.turns[0].content))
        mappings.append(
            {
                "legacy_id": row["id"],
                "legacy_dataset": "eval/dataset/intent_100.jsonl",
                "legacy_label": row["intent"],
                "new_case_id": best.id,
                "mapping_type": "semantic",
            }
        )

    # 4. rag_eval.jsonl: match by document stem overlap then query similarity
    rag_cases = [c for c in main_cases if c.expect.evidence.must_cite_stems]
    for row in load_jsonl(ROOT / "eval/dataset/rag_eval.jsonl"):
        expected = set(row["relevant_doc_ids"])
        pool = [
            c for c in rag_cases if expected.intersection(c.expect.evidence.must_cite_stems)
        ] or rag_cases
        best = max(pool, key=lambda c: _similarity(row["query"], c.turns[0].content))
        mappings.append(
            {
                "legacy_id": row["id"],
                "legacy_dataset": "eval/dataset/rag_eval.jsonl",
                "legacy_label": row["relevant_doc_ids"],
                "new_case_id": best.id,
                "mapping_type": "semantic",
            }
        )

    coverage = {
        "intent_100": 100,
        "rag_eval": 65,
        "e2e_eval": 16,
        "order_product_cases": 29,
        "total_mappings": len(mappings),
        "covered_new_cases": len({m["new_case_id"] for m in mappings}),
    }
    payload = {
        "suite_version": "suite_v1",
        "note": "旧集 ID 到新统一 case ID 的兼容映射；意图/检索集为语义近似映射，专项与 e2e 为显式人工映射。",
        "coverage": coverage,
        "mappings": mappings,
    }
    (SUITE / "legacy_map.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(coverage, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
