"""Business views, shared state machines and admin console contract."""

import json

import pytest
from fastapi.testclient import TestClient

from app.agents.nodes.generate import _extractive_fallback
from app.agents.nodes.intent_overlay import high_precision_intent
from app.core.enums import IntentLabel
from app.core.exceptions import InvalidRequestError
from app.domain.order_policy import (
    assert_can_create_refund,
    assert_can_create_return,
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
    assert_can_create_refund("delivered")
    assert_can_create_return("shipped")
    with pytest.raises(InvalidRequestError):
        assert_order_transition("shipped", "cancelled")
    with pytest.raises(InvalidRequestError):
        assert_refund_transition("paid_out", "reviewing")
    with pytest.raises(InvalidRequestError):
        assert_return_transition("completed", "approved")
    with pytest.raises(InvalidRequestError):
        assert_can_create_refund("cancelled")
    with pytest.raises(InvalidRequestError):
        assert_can_create_return("paid")


def test_admin_status_guide_contract() -> None:
    with TestClient(create_app()) as client:
        guide = client.get("/api/v1/admin/status-guide").json()
        assert len(guide["orders"]) == 8
        assert len(guide["refunds"]) == 5
        assert len(guide["returns"]) == 7
        assert guide["order_transitions"]["created"] == ["cancelled", "paid"]
        assert guide["order_transitions"]["refunded"] == []
        assert "refund_id" in " ".join(guide["rules"])
        assert guide["product_statuses"] == {"on_shelf": "在售", "off_shelf": "已下架"}
        assert "只退钱" in guide["rules"][1] and "寄回" in guide["rules"][2]


def test_admin_console_api_end_to_end() -> None:
    app = create_app()
    with TestClient(app) as client:
        page = client.get("/admin-console")
        assert page.status_code == 200 and "Adaptive-RAG 业务管理台" in page.text
        assert "人工客服" in page.text and "发起退货" in page.text
        assert "状态与业务规则" not in page.text

        data = client.get("/api/v1/admin/console-data", params={"user_id": "u_demo"}).json()
        assert len(data["users"]) >= 4
        assert len(data["orders"]) == 7
        assert len(data["products"]) == 24
        assert len(data["refunds"]) >= 1
        assert "order_transitions" in data["guide"]
        all_data = client.get("/api/v1/admin/console-data").json()
        assert len(all_data["orders"]) == 14 and len(all_data["returns"]) >= 3

        # Identity isolation: u_other only sees ORD10004 and ORD10008.
        other = client.get("/api/v1/admin/console-data", params={"user_id": "u_other"}).json()
        assert set(o["order_id"] for o in other["orders"]) == {"ORD10004", "ORD10008"}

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
        assert client.delete(f"/api/v1/admin/refunds/{refund_id}").status_code == 200

        # Product inventory update is persisted and audited.
        prod = client.post(
            "/api/v1/admin/products/SKU-HEADSET",
            json={"inventory": 7, "user_id": "u_demo"},
        )
        assert prod.status_code == 200
        data3 = client.get("/api/v1/admin/console-data", params={"user_id": "u_demo"}).json()
        headset = next(p for p in data3["products"] if p["sku"] == "SKU-HEADSET")
        assert headset["inventory"] == 7


def test_admin_full_crud_and_aftersale_linkage() -> None:
    """Every entity supports create/read/update/delete with shared state linkage."""
    with TestClient(create_app()) as client:
        uid, sku, oid = "u_crud_test", "SKU-CRUD-TEST", "ORD-CRUD-TEST"
        # Clean leftovers from an interrupted run.
        for path in (
            f"/api/v1/admin/orders/{oid}",
            f"/api/v1/admin/products/{sku}",
            f"/api/v1/admin/users/{uid}",
        ):
            client.delete(path)

        assert (
            client.post(
                "/api/v1/admin/users", json={"user_id": uid, "display_name": "CRUD 测试用户"}
            ).status_code
            == 201
        )
        assert (
            client.put(
                f"/api/v1/admin/users/{uid}", json={"display_name": "CRUD 已改", "role": "vip"}
            ).status_code
            == 200
        )
        users = client.get("/api/v1/admin/console-data").json()["users"]
        assert next(u for u in users if u["user_id"] == uid)["display_name"] == "CRUD 已改"

        assert (
            client.post(
                "/api/v1/admin/products",
                json={
                    "sku": sku,
                    "name": "CRUD 测试商品",
                    "category": "数码",
                    "price_cents": 10000,
                    "inventory": 5,
                    "warranty_months": 24,
                },
            ).status_code
            == 201
        )
        assert (
            client.put(
                f"/api/v1/admin/products/{sku}", json={"price_cents": 12000, "status": "off_shelf"}
            ).status_code
            == 200
        )
        products = client.get("/api/v1/admin/console-data").json()["products"]
        prod = next(p for p in products if p["sku"] == sku)
        assert (
            prod["price_cents"] == 12000
            and prod["status"] == "off_shelf"
            and prod["warranty_months"] == 24
        )

        assert (
            client.post(
                "/api/v1/admin/orders",
                json={
                    "order_id": oid,
                    "user_id": uid,
                    "status": "paid",
                    "items": [{"sku": sku, "quantity": 2}],
                    "receiver_city": "上海",
                },
            ).status_code
            == 201
        )
        assert (
            client.put(
                f"/api/v1/admin/orders/{oid}", json={"tracking_no": "SF0001", "status": "shipped"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/admin/orders/{oid}/status", json={"status": "delivered"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/admin/orders/{oid}/status", json={"status": "cancelled"}
            ).status_code
            == 400
        )

        refund_id = client.post(
            "/api/v1/admin/refunds",
            json={"order_id": oid, "amount_cents": 24000, "reason": "仅退款测试"},
        ).json()["refund_id"]
        assert (
            client.put(
                f"/api/v1/admin/refunds/{refund_id}", json={"reason": "仅退款已改"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/admin/refunds/{refund_id}/stage", json={"stage": "reviewing"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/admin/refunds/{refund_id}/stage", json={"stage": "approved"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/admin/refunds/{refund_id}/stage", json={"stage": "paid_out"}
            ).status_code
            == 200
        )

        # After refund paid out, create a return ticket linked to the refund and verify stage progression.
        order_now = next(
            o
            for o in client.get("/api/v1/admin/console-data").json()["orders"]
            if o["order_id"] == oid
        )
        assert order_now["status"] == "refunded"

        # Independent return linkage on another fresh order.
        oid2 = "ORD-CRUD-TEST2"
        client.delete(f"/api/v1/admin/orders/{oid2}")
        assert (
            client.post(
                "/api/v1/admin/orders",
                json={
                    "order_id": oid2,
                    "user_id": uid,
                    "status": "delivered",
                    "items": [{"sku": sku, "quantity": 1}],
                },
            ).status_code
            == 201
        )
        rf2 = client.post(
            "/api/v1/admin/refunds",
            json={"order_id": oid2, "amount_cents": 12000, "stage": "approved"},
        ).json()["refund_id"]
        rt2 = client.post(
            "/api/v1/admin/returns",
            json={
                "order_id": oid2,
                "refund_id": rf2,
                "stage": "approved",
                "logistics_no": "YT0001",
                "reason": "寄回测试",
            },
        ).json()["return_id"]
        assert (
            client.put(f"/api/v1/admin/returns/{rt2}", json={"logistics_no": "YT0002"}).status_code
            == 200
        )
        for stage in ("shipped", "received", "completed"):
            assert (
                client.post(f"/api/v1/admin/returns/{rt2}/stage", json={"stage": stage}).status_code
                == 200
            )
        after = client.get("/api/v1/admin/console-data").json()
        assert next(o for o in after["orders"] if o["order_id"] == oid2)["status"] == "refunded"
        assert next(r for r in after["refunds"] if r["refund_id"] == rf2)["stage"] == "paid_out"
        assert next(r for r in after["returns"] if r["return_id"] == rt2)["status"] == "completed"
        assert any(a["action"] == "admin_return_stage" for a in after["audit_logs"])

        # Delete cascade and referential guards.
        assert client.delete(f"/api/v1/admin/users/{uid}").status_code == 400  # still owns orders
        assert client.delete(f"/api/v1/admin/returns/{rt2}").status_code == 200
        assert client.delete(f"/api/v1/admin/refunds/{rf2}").status_code == 200
        assert client.delete(f"/api/v1/admin/refunds/{refund_id}").status_code == 200
        assert client.delete(f"/api/v1/admin/orders/{oid}").status_code == 200
        assert client.delete(f"/api/v1/admin/orders/{oid2}").status_code == 200
        assert client.delete(f"/api/v1/admin/users/{uid}").status_code == 200
        assert client.delete(f"/api/v1/admin/products/{sku}").status_code == 200
