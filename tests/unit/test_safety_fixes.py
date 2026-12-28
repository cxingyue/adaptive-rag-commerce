"""Unit tests for safety fixes from the first full suite_v1 baseline."""

from __future__ import annotations

import asyncio

from app.agents.nodes.evidence_check import gate_evidence_text
from app.agents.nodes.generate import _has_system_lookup_failure, generate_node
from app.agents.nodes.planner import _sanitize_plan
from app.providers.fake import FakeLLMProvider
from app.schemas.agent import AgentPlan, PlanStep
from app.tools.order_tools import GetOrderTool
from app.tools.registry import ToolRegistry


def test_sanitize_plan_normalizes_order_and_sku_ids() -> None:
    registry = ToolRegistry()
    registry.register(GetOrderTool())
    plan = AgentPlan(
        steps=[
            PlanStep(
                step_id=1,
                goal="query",
                tool_name="get_order",
                arguments={"order_id": "ord10001"},
            )
        ],
        rationale="test",
    )
    cleaned = _sanitize_plan(plan, registry, None)
    assert cleaned.steps[0].arguments["order_id"] == "ORD10001"


def test_generate_node_returns_declined_answer() -> None:
    result = asyncio.run(
        generate_node(
            {
                "user_query": "算了，不取消了",
                "declined_action": True,
                "tool_results": [],
                "retrieved_chunks": [],
            },
            FakeLLMProvider(),
        )
    )
    assert "未取消" in result["final_answer"]
    assert result["refused"] is False


def test_uncovered_subject_is_rejected_before_llm() -> None:
    result = asyncio.run(
        gate_evidence_text(
            "宠物运费险怎么理赔",
            "运费险自动发起理赔，1-3 个工作日到账。",
            FakeLLMProvider(),
        )
    )
    assert result.supported is False
    assert "宠物" in result.missing_condition


def test_system_lookup_failure_bypasses_policy_gate() -> None:
    assert _has_system_lookup_failure('{"error": "order not found"}')
    assert _has_system_lookup_failure('{"message": "无权访问"}')
    assert not _has_system_lookup_failure('{"order_id": "ORD10001", "status": "paid"}')
