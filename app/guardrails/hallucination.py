"""Faithfulness scoring against retrieved evidence."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.core.exceptions import LLMOutputError, LLMProviderError
from app.prompts.faithfulness import FAITHFULNESS_SYSTEM, FAITHFULNESS_USER
from app.providers.base import LLMProvider
from app.providers.json_parser import parse_model
from app.schemas.retrieval import RetrievedChunk


class FaithfulnessResult(BaseModel):
    supported: bool
    hallucinated_spans: list[str] = Field(default_factory=list)
    rationale: str = ""


class FaithfulnessChecker:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def check(
        self,
        *,
        query: str,
        answer: str,
        chunks: list[RetrievedChunk],
        tool_results_text: str,
    ) -> FaithfulnessResult:
        # Hard rule: claiming a ticket/handoff without a tool-issued ticket_id
        # is a hallucination regardless of what the LLM judge says.
        claims_ticket = any(
            token in answer for token in ("已提交工单", "已转接", "工单号", "已取消订单")
        )
        has_ticket = "ticket_id" in tool_results_text and "escalate_to_human" in tool_results_text
        if claims_ticket and not has_ticket:
            return FaithfulnessResult(
                supported=False,
                hallucinated_spans=[
                    s for s in ("已提交工单", "已转接", "工单号", "已取消订单") if s in answer
                ],
                rationale="claiming_ticket_without_tool_result",
            )
        evidence = "\n".join(f"[{c.chunk_id}] {c.content}" for c in chunks[:8]) or "(none)"
        try:
            response = await self._llm.generate(
                [
                    {"role": "system", "content": FAITHFULNESS_SYSTEM},
                    {
                        "role": "user",
                        "content": FAITHFULNESS_USER.format(
                            query=query,
                            answer=answer,
                            evidence=evidence,
                            tool_results=tool_results_text or "(none)",
                        ),
                    },
                ],
                temperature=0.0,
                max_tokens=256,
                response_format={"type": "json_object"},
            )
            return parse_model(response.content, FaithfulnessResult)
        except (LLMProviderError, LLMOutputError):
            # Fail closed on empty evidence + assertive answer is handled by caller.
            return FaithfulnessResult(supported=True, rationale="checker_unavailable")
