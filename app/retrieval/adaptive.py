"""Adaptive-RAG complexity routing.

Paper mapping (Jeong et al., ACL 2024):
- simple      -> DIRECT (no retrieval) or REFUSE
- single_hop  -> SINGLE (one-shot hybrid retrieval)
- multi_hop   -> MULTI  (Self-RAG iterative retrieval)
- tool needs  -> AGENT  (planner + tools, optional retrieval)

LLM classifier is preferred. Rule fallback keeps the system testable and
available when the model is down.
"""

from __future__ import annotations

import re

from app.core.constants import PROMPT_VERSION_COMPLEXITY
from app.core.enums import IntentLabel, QueryComplexity, RetrievalStrategy
from app.core.exceptions import LLMOutputError, LLMProviderError
from app.prompts.complexity import COMPLEXITY_SYSTEM, COMPLEXITY_USER
from app.providers.base import LLMProvider
from app.providers.json_parser import parse_model
from app.schemas.agent import ComplexityResult, IntentResult

_MULTI_HOP_CUES = (
    "同时",
    "并且",
    "还是",
    "如果",
    "但是已经",
    "过了",
    "既",
    "又",
    " besides",
    "and then",
)
_TOOL_CUES = (
    "订单",
    "物流",
    "快递",
    "运单",
    "退款进度",
    "取消订单",
    "查一下",
    "我的单",
    "order",
    "tracking",
)
_ORDER_ID = re.compile(r"(ORD[-_]?\d{6,}|\d{12,})", re.IGNORECASE)


def rule_based_complexity(query: str, intent: IntentResult) -> ComplexityResult:
    text = query.strip()
    if intent.label == IntentLabel.OUT_OF_SCOPE:
        return ComplexityResult(
            complexity=QueryComplexity.OUT_OF_SCOPE,
            strategy=RetrievalStrategy.REFUSE,
            confidence=0.95,
            rationale="intent_out_of_scope",
        )
    if intent.label in {IntentLabel.GREETING, IntentLabel.CHITCHAT}:
        return ComplexityResult(
            complexity=QueryComplexity.SIMPLE,
            strategy=RetrievalStrategy.DIRECT,
            confidence=0.9,
            rationale="social_or_greeting",
        )
    if (
        intent.label
        in {
            IntentLabel.ORDER_INQUIRY,
            IntentLabel.LOGISTICS,
            IntentLabel.REFUND,
            IntentLabel.RETURN_EXCHANGE,
            IntentLabel.CANCEL_ORDER,
            IntentLabel.HUMAN_HANDOFF,
        }
        or _ORDER_ID.search(text)
        or any(cue in text for cue in _TOOL_CUES)
    ):
        return ComplexityResult(
            complexity=QueryComplexity.TOOL_REQUIRED,
            strategy=RetrievalStrategy.AGENT,
            confidence=0.8,
            rationale="entity_or_transactional_intent",
        )
    hop_cues = sum(1 for cue in _MULTI_HOP_CUES if cue in text)
    if hop_cues >= 1 and len(text) > 18:
        return ComplexityResult(
            complexity=QueryComplexity.MULTI_HOP,
            strategy=RetrievalStrategy.MULTI,
            confidence=0.7,
            rationale="multi_constraint_query",
        )
    return ComplexityResult(
        complexity=QueryComplexity.SINGLE_HOP,
        strategy=RetrievalStrategy.SINGLE,
        confidence=0.75,
        rationale="single_policy_or_faq",
    )


# Intent floor: these labels always need live data (knowledge base, product
# catalog or the human queue). The LLM sometimes marks them `simple` and the
# answer then claims "no data found" without ever querying anything.
_INTENT_STRATEGY_FLOOR: dict[IntentLabel, tuple[QueryComplexity, RetrievalStrategy]] = {
    IntentLabel.FAQ_POLICY: (QueryComplexity.SINGLE_HOP, RetrievalStrategy.SINGLE),
    IntentLabel.COUPON: (QueryComplexity.SINGLE_HOP, RetrievalStrategy.SINGLE),
    IntentLabel.PRODUCT_CONSULT: (QueryComplexity.SINGLE_HOP, RetrievalStrategy.SINGLE),
    IntentLabel.RECOMMENDATION: (QueryComplexity.TOOL_REQUIRED, RetrievalStrategy.AGENT),
    IntentLabel.HUMAN_HANDOFF: (QueryComplexity.TOOL_REQUIRED, RetrievalStrategy.AGENT),
}


def apply_intent_floor(result: ComplexityResult, intent: IntentResult) -> ComplexityResult:
    """Promote DIRECT routes for data-dependent intents to a data-bearing path."""
    if result.strategy != RetrievalStrategy.DIRECT:
        return result
    floor = _INTENT_STRATEGY_FLOOR.get(intent.label)
    if floor is None:
        return result
    complexity, strategy = floor
    return result.model_copy(
        update={
            "complexity": complexity,
            "strategy": strategy,
            "confidence": max(float(result.confidence), 0.9),
            "rationale": f"{result.rationale};floor:{intent.label.value}",
        }
    )


class AdaptiveRouter:
    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    async def route(self, query: str, intent: IntentResult) -> ComplexityResult:
        fallback = apply_intent_floor(rule_based_complexity(query, intent), intent)
        try:
            response = await self._llm.generate(
                [
                    {"role": "system", "content": COMPLEXITY_SYSTEM},
                    {
                        "role": "user",
                        "content": COMPLEXITY_USER.format(
                            query=query,
                            intent=intent.label.value,
                            prompt_version=PROMPT_VERSION_COMPLEXITY,
                        ),
                    },
                ],
                temperature=0.0,
                max_tokens=256,
                response_format={"type": "json_object"},
            )
            parsed = parse_model(response.content, ComplexityResult)
            return apply_intent_floor(parsed, intent)
        except (LLMProviderError, LLMOutputError):
            return fallback
