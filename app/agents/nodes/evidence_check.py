"""LLM-based evidence sufficiency gate for policy questions."""

from __future__ import annotations

import re

from pydantic import BaseModel

from app.core.exceptions import LLMOutputError, LLMProviderError
from app.prompts.evidence_gate import EVIDENCE_GATE_SYSTEM, EVIDENCE_GATE_USER
from app.providers.base import LLMProvider
from app.providers.json_parser import parse_model
from app.schemas.retrieval import RetrievedChunk
from app.services.seed import PRODUCTS

EVIDENCE_GAP_ANSWER = "当前资料未提供关于该情况的规定，无法确认，建议补充订单号或转人工核实。"

_ENTITY_RE = re.compile(r"ORD\d{4,}|SKU[-_][A-Za-z0-9_-]+", re.IGNORECASE)
# Policy chunks are site-wide rules; a catalog product name in the question
# (e.g. 蓝牙音箱) need not be repeated verbatim in the policy text.
_CATALOG_NAMES = sorted((row[1] for row in PRODUCTS), key=len, reverse=True)
# Subjects the policy corpus intentionally does not cover. Without an explicit
# boundary check the generator extrapolates site-wide rules to them.
_UNCOVERED_SUBJECTS = ("宠物", "比特币", "加密货币", "手写情书")


class EvidenceGateResult(BaseModel):
    supported: bool
    missing_condition: str = ""
    rationale: str = ""


def policy_query(query: str) -> str:
    """Strip entity IDs that are answered by tools, not the knowledge base."""
    cleaned = _ENTITY_RE.sub("", query)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ，,；;。")
    cleaned = re.sub(r"查下\s*的", "查下", cleaned)
    for name in _CATALOG_NAMES:
        if name in cleaned:
            cleaned = cleaned.replace(name, "定制商品" if name.startswith("定制") else "商品")
    return cleaned or query


async def gate_evidence_text(query: str, evidence: str, llm: LLMProvider) -> EvidenceGateResult:
    question = policy_query(query)
    for subject in _UNCOVERED_SUBJECTS:
        if subject in question and subject not in evidence:
            return EvidenceGateResult(
                supported=False,
                missing_condition=f"资料未覆盖「{subject}」场景的具体规定",
                rationale="subject_not_in_corpus",
            )
    try:
        response = await llm.generate(
            [
                {"role": "system", "content": EVIDENCE_GATE_SYSTEM},
                {
                    "role": "user",
                    "content": EVIDENCE_GATE_USER.format(query=question, evidence=evidence),
                },
            ],
            temperature=0.0,
            max_tokens=200,
            response_format={"type": "json_object"},
        )
        return parse_model(response.content, EvidenceGateResult)
    except (LLMProviderError, LLMOutputError):
        # Fail open on model errors: provider outages must not become refusals.
        return EvidenceGateResult(supported=True, rationale="gate_unavailable")


async def gate_chunks(
    query: str, chunks: list[RetrievedChunk], llm: LLMProvider, *, limit: int = 6
) -> EvidenceGateResult:
    evidence = "\n\n".join(
        f"[{c.chunk_id}] {c.title} / {c.section}\n{c.content}" for c in chunks[:limit]
    )
    return await gate_evidence_text(query, evidence, llm)
