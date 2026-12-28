"""LLM judge for faithfulness and citation support (Phase 3).

Complements the deterministic rule judge: rules decide pass/fail, this module
measures whether answers stay faithful to the evidence and citations.

Usage:
    python -m eval.suite.model_judge --report eval/suite/reports/latest.json --limit 30
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "eval" / "suite"
REPORTS = SUITE / "reports"
KNOWLEDGE = ROOT / "knowledge"

MODEL_JUDGE_SYSTEM = """你是电商客服 RAG 系统的离线评测裁判。只依据给定证据判断，不使用外部知识。
输出严格 JSON：{"faithful": bool, "citation_support": bool, "rationale": "不超过60字的中文理由"}
判定口径：
- faithful：答案中的具体事实（时效、金额、订单状态、政策条件、商品属性）是否都能在证据中找到直接依据；若证据不足但答案编造结论，则 false。
- citation_support：政策/知识类答案所声明的引用是否支撑核心结论；若未引用或引用与结论无关则 false。订单/商品类答案由工具结果支撑，citation_support=true。
- 固定拒答文案（资料未提供/无法确认/建议转人工）视为 faithful=true、citation_support=true。
- 只判断忠实度与引用支持，不评价意图分类或策略选择。"""


class ModelVerdict(BaseModel):
    faithful: bool
    citation_support: bool
    rationale: str = ""


def _evidence_text(case: dict[str, Any], row: dict[str, Any]) -> str:
    """Combine expected evidence documents (and actual citations if present)."""
    exp = case.get("expect", {}).get("evidence", {})
    stems = set(exp.get("must_cite_stems") or []) | set(exp.get("any_cite_stems") or [])
    citations = row.get("citations") or []
    for turn_citations in citations[-1:] if citations else []:
        for citation in turn_citations or []:
            title = str(citation.get("title") or "")
            if title:
                stems.add(title)
            doc = str(citation.get("document_id") or "")
            if doc:
                stems.add(re.sub(r"_[0-9a-f]{8}$", "", doc))
    blocks = []
    for stem in sorted(stems)[:4]:
        for path in sorted(KNOWLEDGE.glob(f"{stem}*.md"))[:2]:
            blocks.append(f"[{path.stem}]\n{path.read_text(encoding='utf-8')[:1800]}")
    if not blocks:
        return "（无知识库证据，本题以工具/边界为主）"
    return "\n\n".join(blocks)


def select_rows(report: dict[str, Any], limit: int = 0, seed: int = 42) -> list[dict[str, Any]]:
    rows = [r for r in report.get("rows") or [] if (r.get("answers") or [""])[-1]]
    if limit and limit < len(rows):
        rows = random.Random(seed).sample(rows, limit)
    return rows


async def _judge_one(llm, case: dict[str, Any], row: dict[str, Any]) -> dict[str, Any] | None:
    question = " → ".join(t["content"] for t in case["turns"])
    answer = (row.get("answers") or [""])[-1]
    evidence = _evidence_text(case, row)
    user = (
        f"问题：{question}\n\n"
        f"期望要点：{json.dumps(case.get('expect', {}), ensure_ascii=False)[:600]}\n\n"
        f"证据：{evidence}\n\n"
        f"系统回答：{answer[:1200]}"
    )
    try:
        response = await llm.generate(
            [
                {"role": "system", "content": MODEL_JUDGE_SYSTEM},
                {"role": "user", "content": user},
            ],
            temperature=0.0,
            max_tokens=200,
            response_format={"type": "json_object"},
        )
        verdict = ModelVerdict.model_validate_json(response.content)
    except Exception as exc:  # noqa: BLE001 - provider errors must not abort offline judging
        return {"case_id": row["verdict"]["case_id"], "error": str(exc)[:160]}
    return {
        "case_id": row["verdict"]["case_id"],
        "faithful": verdict.faithful,
        "citation_support": verdict.citation_support,
        "label": verdict.faithful and verdict.citation_support,
        "rationale": verdict.rationale,
    }


async def run(report: dict[str, Any], limit: int, seed: int) -> dict[str, Any]:
    from app.config.settings import get_settings
    from app.providers.deepseek import DeepSeekProvider

    settings = get_settings()
    if not settings.llm_configured:
        raise RuntimeError("LLM is not configured; set DEEPSEEK_API_KEY in .env")
    llm = DeepSeekProvider(settings)
    selected = select_rows(report, limit=limit, seed=seed)
    results = []
    for row in selected:
        res = await _judge_one(llm, row["case"], row)
        if res is not None:
            results.append(res)
    ok = [r for r in results if "label" in r]
    return {
        "judge": "llm_faithfulness_v1",
        "n": len(results),
        "scored": len(ok),
        "errors": len(results) - len(ok),
        "faithfulness": round(sum(r["faithful"] for r in ok) / len(ok), 4) if ok else None,
        "citation_support": (
            round(sum(r["citation_support"] for r in ok) / len(ok), 4) if ok else None
        ),
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, default=REPORTS / "latest.json")
    parser.add_argument("--out", type=Path, default=REPORTS / "model_judge.json")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    report = json.loads(args.report.read_text(encoding="utf-8"))
    output = asyncio.run(run(report, args.limit, args.seed))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {k: v for k, v in output.items() if k != "results"}, ensure_ascii=False, indent=2
        )
    )


if __name__ == "__main__":
    main()
