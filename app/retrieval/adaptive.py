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
    "我的单",
    "order",
    "tracking",
)
_PRODUCT_DATA_CUES = (
    "多少钱",
    "价格",
    "有货",
    "库存",
    "推荐",
    "礼物",
    "买什么",
    "选购",
    "有哪些",
    "商品链接",
    "SKU-",
    "参数",
    "规格",
    "运动鞋",
    "跑步鞋",
    "降噪耳机",
    "T恤",
    "马克杯",
    "保温杯",
    "双肩包",
    "蓝牙音箱",
    "台灯",
    "围巾",
)
_POLICY_ONLY_CUES = ("能退吗", "退货政策", "保修", "怎么赔", "退款政策", "规则", "7天无理由")
_ORDER_ID = re.compile(r"(ORD[-_]?\d{4,}|\d{12,})", re.IGNORECASE)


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
            IntentLabel.RECOMMENDATION,
            IntentLabel.PRODUCT_CONSULT,
        }
        or _ORDER_ID.search(text)
        or any(cue in text for cue in _TOOL_CUES)
        or (
            any(cue in text for cue in _PRODUCT_DATA_CUES)
            and not any(cue in text for cue in _POLICY_ONLY_CUES)
        )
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
    IntentLabel.PRODUCT_CONSULT: (QueryComplexity.TOOL_REQUIRED, RetrievalStrategy.AGENT),
    IntentLabel.RECOMMENDATION: (QueryComplexity.TOOL_REQUIRED, RetrievalStrategy.AGENT),
    IntentLabel.HUMAN_HANDOFF: (QueryComplexity.TOOL_REQUIRED, RetrievalStrategy.AGENT),
    IntentLabel.ORDER_INQUIRY: (QueryComplexity.TOOL_REQUIRED, RetrievalStrategy.AGENT),
    IntentLabel.LOGISTICS: (QueryComplexity.TOOL_REQUIRED, RetrievalStrategy.AGENT),
    IntentLabel.CANCEL_ORDER: (QueryComplexity.TOOL_REQUIRED, RetrievalStrategy.AGENT),
}
_ENTITY_INTENTS = {
    IntentLabel.ORDER_INQUIRY,
    IntentLabel.LOGISTICS,
    IntentLabel.CANCEL_ORDER,
    IntentLabel.HUMAN_HANDOFF,
    IntentLabel.RECOMMENDATION,
    IntentLabel.PRODUCT_CONSULT,
}


def apply_intent_floor(
    result: ComplexityResult, intent: IntentResult, *, query: str = ""
) -> ComplexityResult:
    """Promote under-routed queries for data-dependent intents to a data path.

    DIRECT always yields to the intent floor; SINGLE yields when the intent is
    entity/catalog driven or the query contains an explicit order identifier.
    """
    # Any query carrying an explicit order identifier needs live order data,
    # even when the LLM classifier labels it as a policy/multi-hop question.
    if (
        _ORDER_ID.search(query)
        and intent.label
        not in {IntentLabel.OUT_OF_SCOPE, IntentLabel.GREETING, IntentLabel.CHITCHAT}
        and result.strategy
        in {
            RetrievalStrategy.DIRECT,
            RetrievalStrategy.SINGLE,
            RetrievalStrategy.MULTI,
        }
    ):
        return result.model_copy(
            update={
                "complexity": QueryComplexity.TOOL_REQUIRED,
                "strategy": RetrievalStrategy.AGENT,
                "confidence": max(float(result.confidence), 0.92),
                "rationale": f"{result.rationale};floor:order_id_entity",
            }
        )
    floor = _INTENT_STRATEGY_FLOOR.get(intent.label)
    if floor is None:
        return result
    if result.strategy not in {
        RetrievalStrategy.DIRECT,
        RetrievalStrategy.SINGLE,
        RetrievalStrategy.MULTI,
    }:
        return result
    if result.strategy == RetrievalStrategy.MULTI and not (
        floor[1] == RetrievalStrategy.AGENT
        and intent.label in {IntentLabel.RECOMMENDATION, IntentLabel.PRODUCT_CONSULT}
    ):
        return result
    if result.strategy == RetrievalStrategy.SINGLE and not (
        floor[1] == RetrievalStrategy.AGENT
        and (intent.label in _ENTITY_INTENTS or _ORDER_ID.search(query))
    ):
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

    async def route_with_source(
        self, query: str, intent: IntentResult
    ) -> tuple[ComplexityResult, str, str]:
        """Return (result, source, fallback_reason) for trace observability."""
        fallback = apply_intent_floor(rule_based_complexity(query, intent), intent, query=query)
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
            return apply_intent_floor(parsed, intent, query=query), "llm", ""
        except (LLMProviderError, LLMOutputError) as exc:
            return fallback, "rule_fallback", type(exc).__name__

    async def route(self, query: str, intent: IntentResult) -> ComplexityResult:
        result, _, _ = await self.route_with_source(query, intent)
        return result
