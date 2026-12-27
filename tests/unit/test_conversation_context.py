"""Unit tests for multi-turn context inheritance and multi-intent detection."""

from __future__ import annotations

import json

from app.agents.nodes.context import context_hint, conversation_context, expanded_query
from app.agents.nodes.generate import _tool_fact_summary
from app.agents.nodes.planner import _tool_arguments
from app.skills.loader import is_multi_intent


class _Msg:
    def __init__(self, role: str, content: str) -> None:
        self.role = role
        self.content = content


def test_conversation_context_inherits_order_slot() -> None:
    history = [_Msg("user", "ORD10003 还没发货吧"), _Msg("assistant", "未发货，已支付。")]
    ctx = conversation_context(history, "那帮我取消它")
    assert ctx["recent_order_ids"] == ["ORD10003"]
    assert ctx["coreferential"] is True
    assert "ORD10003" in context_hint(ctx)
    assert expanded_query("那帮我取消它", ctx) == "ORD10003 还没发货吧；那帮我取消它"
    assert _tool_arguments("cancel_order", "那帮我取消它", ctx) == {"order_id": "ORD10003"}


def test_elliptical_followup_expands_for_retrieval() -> None:
    history = [_Msg("user", "查下 ORD10001 的退款进度"), _Msg("assistant", "暂无退款记录。")]
    ctx = conversation_context(history, "一般审核要多久")
    assert "退款进度" in expanded_query("一般审核要多久", ctx)


def test_multi_intent_detection() -> None:
    assert is_multi_intent("我想查 ORD10001 的物流，顺便问下降噪耳机多少钱")
    assert not is_multi_intent("把 ORD10001 和 ORD10003 都取消掉")
    assert not is_multi_intent("退款政策是什么")


def test_tool_fact_summary_is_faithful() -> None:
    raw = json.dumps(
        [
            {
                "name": "get_order",
                "success": True,
                "output": {
                    "order_id": "ORD10002",
                    "status": "delivered",
                    "items": [{"name": "定制马克杯", "customized": True}],
                },
            }
        ],
        ensure_ascii=False,
    )
    summary = _tool_fact_summary(raw)
    assert "ORD10002" in summary
    assert "customized=True" in summary
    assert "不可用" not in summary
