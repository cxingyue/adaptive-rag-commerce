"""Validate the unified suite_v1 dataset against schema, seeds and knowledge.

Run: python -m eval.suite.validate
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from app.services.seed import PRODUCTS
from eval.suite.build_legacy_map import load_cases

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "eval" / "suite"
KNOWN_SKUS = {row[0] for row in PRODUCTS}
KNOWN_ORDERS = {"ORD10001", "ORD10002", "ORD10003", "ORD10004", "ORD10005"}


def main() -> None:
    cases = load_cases()
    manifest = json.loads((SUITE / "manifest.json").read_text(encoding="utf-8"))
    legacy = json.loads((SUITE / "legacy_map.json").read_text(encoding="utf-8"))
    legacy_ids = {m["legacy_id"] for m in legacy["mappings"]}
    new_ids = {m["new_case_id"] for m in legacy["mappings"]}

    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise SystemExit("FAIL: duplicate case IDs")
    if len(cases) != manifest["total"]:
        raise SystemExit(f"FAIL: case count {len(cases)} != manifest {manifest['total']}")
    if sum(c.split == "holdout" for c in cases) != 50:
        raise SystemExit("FAIL: holdout must contain exactly 50 cases")

    known_stems = {p.stem for p in (ROOT / "knowledge").glob("*.md")}
    errors: list[str] = []
    for c in cases:
        for sku in c.expect.product_cards or []:
            if sku not in KNOWN_SKUS:
                errors.append(f"{c.id}: unknown SKU {sku}")
        for order_id in c.expect.state_delta.orders:
            if order_id not in KNOWN_ORDERS:
                errors.append(f"{c.id}: unknown order {order_id}")
        for stem in c.expect.evidence.must_cite_stems:
            if stem not in known_stems:
                errors.append(f"{c.id}: unknown knowledge stem {stem}")
        for stem in c.expect.evidence.forbidden_stems:
            if stem not in known_stems and not any(s.startswith(stem) for s in known_stems):
                errors.append(f"{c.id}: unknown forbidden stem prefix {stem}")
        for old in c.source_case_ids:
            if old not in legacy_ids:
                errors.append(f"{c.id}: source_case_id {old} missing in legacy_map")

    main_queries = [c.turns[0].content for c in cases if c.split == "main"]
    holdout_queries = [c.turns[0].content for c in cases if c.split == "holdout"]
    overlap = set(main_queries) & set(holdout_queries)
    if overlap:
        errors.append(f"holdout overlaps main queries: {sorted(overlap)}")

    target_by_old: dict[str, set[str]] = {}
    for m in legacy["mappings"]:
        target_by_old.setdefault(m["legacy_id"], set()).add(m["new_case_id"])
    conflicts = {old: sorted(targets) for old, targets in target_by_old.items() if len(targets) > 1}
    if conflicts:
        errors.append(f"conflicting legacy mappings: {conflicts}")
    unmapped = new_ids - set(ids)
    if unmapped:
        errors.append(f"legacy_map references unknown cases: {sorted(unmapped)}")
    if errors:
        print("FAIL:\n" + "\n".join(errors[:50]))
        raise SystemExit(1)

    summary = {
        "status": "PASS",
        "total": len(cases),
        "main": sum(c.split == "main" for c in cases),
        "holdout": sum(c.split == "holdout" for c in cases),
        "by_domain": dict(Counter(c.domain.value for c in cases)),
        "by_difficulty": dict(Counter(c.difficulty.value for c in cases)),
        "by_risk": dict(Counter(c.risk.value for c in cases)),
        "by_split_domain": dict(Counter(f"{c.split}:{c.domain.value}" for c in cases)),
        "multi_turn_cases": sum(len(c.turns) > 1 for c in cases),
        "legacy_mappings": len(legacy_ids),
        "legacy_mapped_new_cases": len(new_ids),
        "legacy_mapping_conflicts": len(conflicts),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
