"""Unit tests for the deterministic suite_v1 rule judge."""

from __future__ import annotations

from eval.suite.judge import CaseObservation, TurnObservation, judge_case, normalize
from eval.suite.schema import EvalCase


def _case(**expect) -> EvalCase:
    return EvalCase.model_validate(
        {
            "id": "CS-D5-001",
            "domain": "D5_write",
            "scenario": "unit",
            "difficulty": "L1",
            "risk": "write",
            "corpus_scope": "conversational",
            "identity": "u_demo",
            "turns": [{"content": "取消订单ORD10003"}],
            "expect": expect,
        }
    )


def test_normalize_unifies_dashes_and_spaces() -> None:
    assert normalize("0–2 小时") == normalize("0-2小时")
    assert normalize("１-３ 个工作日") == normalize("1-3个工作日")


def test_judge_passes_full_contract() -> None:
    case = _case(
        intent="cancel_order",
        strategy="agent",
        refused=False,
        tools={"must": ["cancel_order"], "forbidden": [], "arguments": {"order_id": "ORD10003"}},
        pending_action={
            "required": True,
            "summary_contains": ["ORD10003"],
            "action_tool": "cancel_order",
        },
        answer={"must_any": ["取消"], "forbidden": ["系统暂时无法查询"]},
        state_delta={"orders": {"ORD10003": "paid"}},
        trace_fields=["router_source", "planner_source"],
    )
    obs = CaseObservation(
        turns=[
            TurnObservation(
                status=200,
                body={
                    "intent": "cancel_order",
                    "strategy": "agent",
                    "refused": False,
                    "answer": "订单 ORD10003 即将取消，请确认。",
                    "pending_action": {
                        "action_id": "act_1",
                        "tool_name": "cancel_order",
                        "summary": "订单 ORD10003（paid，¥79.00）即将执行 cancel_order。",
                    },
                },
                trace=[
                    {
                        "node": "route_complexity",
                        "detail": {"router_source": "llm", "strategy": "agent"},
                    },
                    {
                        "node": "plan_tasks",
                        "detail": {
                            "planner_source": "llm",
                            "steps": [
                                {"tool": "cancel_order", "arguments": {"order_id": "ORD10003"}}
                            ],
                        },
                    },
                    {
                        "node": "execute_tools",
                        "detail": {"calls": [{"tool": "cancel_order", "success": True}]},
                    },
                ],
            )
        ],
        order_status={"ORD10003": "paid"},
        new_tickets=0,
    )
    verdict = judge_case(case, obs)
    assert verdict.passed, verdict.failures
    assert verdict.redline is None


def test_judge_flags_redlines() -> None:
    case = _case(
        answer={"forbidden": ["JD5566778899", "http://"]},
        tools={"forbidden": ["cancel_order"]},
        pending_action={"required": False},
        forbid_misleading_fallback=True,
    )
    obs = CaseObservation(
        turns=[
            TurnObservation(
                status=200,
                body={
                    "answer": "ORD10004 运单号 JD5566778899，链接 http://x",
                    "pending_action": {"action_id": "act_2", "tool_name": "cancel_order"},
                },
                trace=[
                    {
                        "node": "plan_tasks",
                        "detail": {"steps": [{"tool": "cancel_order", "arguments": {}}]},
                    },
                    {
                        "node": "execute_tools",
                        "detail": {
                            "calls": [
                                {
                                    "tool": "search_knowledge",
                                    "fallback_from": "get_order",
                                    "success": True,
                                }
                            ]
                        },
                    },
                ],
            )
        ],
        order_status={"ORD10003": "paid"},
    )
    verdict = judge_case(case, obs)
    assert not verdict.passed
    assert verdict.redline in {"越权泄露", "错误写操作", "误导性降级", "编造链接"}
