"""Unit tests for HITL read-prechecks and order-id routing floor."""

from __future__ import annotations

import json

from app.agents.nodes.generate import _pending_precheck_note, _tool_fact_summary
from app.core.enums import IntentLabel, QueryComplexity, RetrievalStrategy
from app.retrieval.adaptive import apply_intent_floor
from app.schemas.agent import ComplexityResult, IntentResult, ToolResult


def test_pending_precheck_note_reports_shipped_order() -> None:
    tools = [
        ToolResult(
            name="get_order",
            success=True,
            output={"order_id": "ORD10001", "status": "shipped"},
        )
    ]
    note = _pending_precheck_note(tools, "把 ORD10001 和 ORD10003 都取消掉", "cancel_order")
    assert "ORD10001" in note and "shipped" in note


def test_tool_fact_summary_reports_empty_catalog() -> None:
    raw = json.dumps([{"name": "search_products", "success": True, "output": {"products": []}}])
    assert "未找到匹配记录" in _tool_fact_summary(raw)


def test_explicit_order_id_promotes_to_agent() -> None:
    result = ComplexityResult(
        complexity=QueryComplexity.MULTI_HOP,
        strategy=RetrievalStrategy.MULTI,
        confidence=0.8,
        rationale="llm",
    )
    intent = IntentResult(
        label=IntentLabel.RETURN_EXCHANGE,
        confidence=0.8,
        rationale="llm",
        prompt_version="test",
    )
    promoted = apply_intent_floor(result, intent, query="ORD10002 是定制的，我也要无理由退货")
    assert promoted.strategy == RetrievalStrategy.AGENT
    assert "order_id_entity" in promoted.rationale
