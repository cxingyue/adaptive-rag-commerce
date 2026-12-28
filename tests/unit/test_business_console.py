"""Business views, shared state machines and admin console contract."""

import json

import pytest
from fastapi.testclient import TestClient

from app.agents.nodes.generate import _extractive_fallback
from app.agents.nodes.intent_overlay import high_precision_intent
from app.core.enums import IntentLabel
from app.core.exceptions import InvalidRequestError
from app.domain.order_policy import (
    assert_order_transition,
    assert_refund_transition,
    assert_return_transition,
)
from app.domain.views import format_yuan, render_refunds, render_tool_result
from app.main import create_app
from app.schemas.agent import ToolResult


def test_views_render_human_sentences_without_raw_fields() -> None:
    assert format_yuan(29900) == "¥299.00"
    order = render_tool_result(
        "get_order",
        {
            "order_id": "ORD10001",
            "status": "shipped",
            "total_cents": 29900,
            "tracking_no": "SF1234567890",
        },
    )
    assert "已发货" in order and "¥299.00" in order and "顺丰 SF1234567890" in order
    assert "total_cents=" not in order and "status=" not in order
    refund = render_refunds(
        [
            {
                "refund_id": "RF001",
                "status": "reviewing",
                "amount_cents": 29900,
                "arrival_channel": "原路退回",
                "expected_arrival": "审核通过后 1-3 个工作日",
            }
        ],
        "ORD10001",
    )
    assert "审核中" in refund and "¥299.00" in refund and "原路退回" in refund


def test_extractive_fallback_renders_tools_instead_of_raw_dicts() -> None:
    tools = [
        ToolResult(
            name="get_refund_status",
            success=True,
            output={"order_id": "ORD10001", "refunds": []},
        )
    ]
    tool_text = json.dumps([t.model_dump() for t in tools], ensure_ascii=False)
    answer = _extractive_fallback("退款到哪了", "(无检索结果)", tool_text, tools)
    assert "ORD10001" in answer and "没有退款单" in answer
    assert "无法生成文字说明" not in answer and "refunds=" not in answer


@pytest.mark.parametrize(
    ("query", "label"),
    [
        ("我只是想查退款到哪了，不是要再申请退款：ORD10001", IntentLabel.REFUND),
        ("我不是要新申请退款，只是想查退款到哪了，不是要新申请退款：ORD10001", IntentLabel.REFUND),
        ("别再取消订单了，我只是想看 ORD10003 的状态", IntentLabel.ORDER_INQUIRY),
    ],
)
def test_negation_clarification_stays_read_only(query: str, label: IntentLabel) -> None:
    assert high_precision_intent(query) == label


def test_shared_state_machines_reject_illegal_jumps() -> None:
    assert_order_transition("paid", "cancelled")
    assert_refund_transition("requested", "reviewing")
    assert_return_transition("approved", "shipped")
    with pytest.raises(InvalidRequestError):
        assert_order_transition("shipped", "cancelled")
    with pytest.raises(InvalidRequestError):
        assert_refund_transition("paid_out", "reviewing")
    with pytest.raises(InvalidRequestError):
        assert_return_transition("completed", "approved")


def test_admin_console_api_end_to_end() -> None:
    app = create_app()
    with TestClient(app) as client:
        page = client.get("/admin-console")
        assert page.status_code == 200 and "Adaptive-RAG 业务管理台" in page.text

        data = client.get("/api/v1/admin/console-data", params={"user_id": "u_demo"}).json()
        assert len(data["users"]) >= 2
        assert len(data["orders"]) == 4
        assert len(data["products"]) == 10
        assert "orders" in data["transitions"]

        # Identity isolation: u_other sees only ORD10004.
        other = client.get("/api/v1/admin/console-data", params={"user_id": "u_other"}).json()
        assert [o["order_id"] for o in other["orders"]] == ["ORD10004"]

        # Illegal transition (shipped -> cancelled) is rejected by the shared policy.
        bad = client.post(
            "/api/v1/admin/orders/ORD10001/status",
            json={"status": "cancelled", "user_id": "u_demo"},
        )
        assert bad.status_code == 400

        # Create refund, advance stage, and confirm the Agent reads the same DB.
        created = client.post(
            "/api/v1/admin/orders/ORD10001/refunds",
            json={"reason": "管理台端到端验证", "user_id": "u_demo"},
        )
        assert created.status_code == 200
        refund_id = created.json()["refund_id"]
        advanced = client.post(
            f"/api/v1/admin/refunds/{refund_id}/stage",
            json={"stage": "reviewing", "user_id": "u_demo"},
        )
        assert advanced.status_code == 200
        data2 = client.get("/api/v1/admin/console-data", params={"user_id": "u_demo"}).json()
        assert any(
            r["refund_id"] == refund_id and r["stage"] == "reviewing" for r in data2["refunds"]
        )
        assert any(a["action"] == "admin_refund_stage" for a in data2["audit_logs"])

        # Product inventory update is persisted and audited.
        prod = client.post(
            "/api/v1/admin/products/SKU-HEADSET",
            json={"inventory": 7, "user_id": "u_demo"},
        )
        assert prod.status_code == 200
        data3 = client.get("/api/v1/admin/console-data", params={"user_id": "u_demo"}).json()
        headset = next(p for p in data3["products"] if p["sku"] == "SKU-HEADSET")
        assert headset["inventory"] == 7
