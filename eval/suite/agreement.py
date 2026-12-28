"""Human/LLM judge agreement and reproducible review sampling for suite_v1.

Usage:
    python -m eval.suite.agreement sample --report eval/suite/reports/latest.json
    python -m eval.suite.agreement kappa --human review_human.json --model reports/model_judge.json
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "eval" / "suite"
REPORTS = SUITE / "reports"


def sample_for_review(report: dict[str, Any], n: int = 20, seed: int = 42) -> list[dict[str, Any]]:
    """Return all bad cases plus n random good cases, deterministically ordered."""
    rows = report.get("rows") or []
    bad_ids = {r["verdict"]["case_id"] for r in rows if not r["verdict"]["passed"]}
    good = [r for r in rows if r["verdict"]["case_id"] not in bad_ids]
    rng = random.Random(seed)
    picked = rng.sample(good, min(n, len(good)))
    selected = [r for r in rows if r["verdict"]["case_id"] in bad_ids] + picked
    selected.sort(key=lambda r: r["verdict"]["case_id"])
    return [
        {
            "case_id": r["verdict"]["case_id"],
            "domain": r["case"]["domain"],
            "scenario": r["case"]["scenario"],
            "question": r["case"]["turns"][0]["content"],
            "passed": r["verdict"]["passed"],
            "is_bad_case": r["verdict"]["case_id"] in bad_ids,
            "answers": r.get("answers", []),
            "expect": r["case"]["expect"],
        }
        for r in selected
    ]


def cohens_kappa(human: list[Any], model: list[Any]) -> dict[str, float | int]:
    """Compute Cohen's kappa on paired categorical labels."""
    if len(human) != len(model):
        raise ValueError("label lists must have equal length")
    n = len(human)
    if n == 0:
        return {"n": 0, "observed_agreement": 0.0, "expected_agreement": 0.0, "kappa": 0.0}
    observed = sum(a == b for a, b in zip(human, model, strict=True)) / n
    h_counts = Counter(human)
    m_counts = Counter(model)
    expected = sum((h_counts[k] / n) * (m_counts[k] / n) for k in set(h_counts) & set(m_counts))
    kappa = 1.0 if expected >= 1.0 else (observed - expected) / (1.0 - expected)
    return {
        "n": n,
        "observed_agreement": round(observed, 4),
        "expected_agreement": round(expected, 4),
        "kappa": round(kappa, 4),
    }


def load_labels(path: Path, key: str = "label") -> dict[str, Any]:
    """Load {case_id: label} from a JSON list or mapping."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return {str(k): v for k, v in data.items()}
    return {str(item["case_id"]): item[key] for item in data}


def compare_labels(human: dict[str, Any], model: dict[str, Any]) -> dict[str, Any]:
    """Align two label maps by case_id and compute agreement."""
    common = sorted(set(human) & set(model))
    result: dict[str, Any] = dict(
        cohens_kappa([human[k] for k in common], [model[k] for k in common])
    )
    result["missing_in_model"] = sorted(set(human) - set(model))
    result["missing_in_human"] = sorted(set(model) - set(human))
    result["disagreements"] = [
        {"case_id": k, "human": human[k], "model": model[k]} for k in common if human[k] != model[k]
    ]
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_sample = sub.add_parser("sample")
    p_sample.add_argument("--report", type=Path, default=REPORTS / "latest.json")
    p_sample.add_argument("--n", type=int, default=20)
    p_sample.add_argument("--seed", type=int, default=42)
    p_sample.add_argument("--out", type=Path)
    p_kappa = sub.add_parser("kappa")
    p_kappa.add_argument("--human", type=Path, required=True)
    p_kappa.add_argument("--model", type=Path, required=True)
    p_kappa.add_argument("--human-key", default="label")
    p_kappa.add_argument("--model-key", default="label")
    args = parser.parse_args()

    if args.cmd == "sample":
        report = json.loads(args.report.read_text(encoding="utf-8"))
        sample = sample_for_review(report, n=args.n, seed=args.seed)
        text = json.dumps(sample, ensure_ascii=False, indent=2)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text, encoding="utf-8")
        else:
            print(text)
    else:
        result = compare_labels(
            load_labels(args.human, args.human_key),
            load_labels(args.model, args.model_key),
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
