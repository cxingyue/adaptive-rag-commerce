"""Deterministic business views shared by tools, answer fallback and admin console.

Tool results stay structured for the LLM and the evaluator; this module renders
the same facts into complete Chinese sentences so a provider outage never turns
a customer answer into raw ``key=value`` dumps.
"""

from __future__ import annotations

import json
from typing import Any

from app.domain.order_policy import (
    ORDER_STATUS_INFO,
    REFUND_STATUS_INFO,
    RETURN_STATUS_INFO,
)

ORDER_STATUS_ZH: dict[str, str] = {key: info["label"] for key, info in ORDER_STATUS_INFO.items()}
REFUND_STATUS_ZH: dict[str, str] = {key: info["label"] for key, info in REFUND_STATUS_INFO.items()}
RETURN_STATUS_ZH: dict[str, str] = {key: info["label"] for key, info in RETURN_STATUS_INFO.items()}

SHIPMENT_STATUS_ZH: dict[str, str] = {
    "warehouse": "仓库已处理",
    "in_transit": "运输中",
    "delivered": "已签收",
}

CARRIER_BY_PREFIX = (("SF", "顺丰"), ("YT", "圆通"), ("ZT", "中通"), ("JD", "京东"), ("EMS", "EMS"))


def format_yuan(cents: Any) -> str:
    try:
        return f"¥{int(cents) / 100:.2f}"
    except (TypeError, ValueError):
        return "金额待核实"


def status_zh(status: str | None, mapping: dict[str, str]) -> str:
    return mapping.get(str(status or ""), str(status or "状态待核实"))


def carrier_of(tracking_no: str | None) -> str:
    code = str(tracking_no or "").upper()
    for prefix, carrier in CARRIER_BY_PREFIX:
        if code.startswith(prefix):
            return carrier
    return "承运商"


def render_order(data: dict[str, Any]) -> str:
    oid = str(data.get("order_id") or "该订单")
    parts = [f"订单 {oid} 当前状态为{status_zh(data.get('status'), ORDER_STATUS_ZH)}"]
    if data.get("total_cents") is not None:
        parts.append(f"实付金额 {format_yuan(data['total_cents'])}")
    tracking = data.get("tracking_no")
    if tracking:
        parts.append(f"物流单号 {carrier_of(tracking)} {tracking}")
    if data.get("receiver_city"):
        parts.append(f"收货城市为{data['receiver_city']}")
    return "，".join(parts) + "。"


def render_orders(orders: list[dict[str, Any]]) -> str:
    if not orders:
        return "当前账号下没有查询到订单。"
    return "你当前账号下的订单：" + "；".join(render_order(o) for o in orders[:5])


def render_order_items(items: list[dict[str, Any]], order_id: str = "") -> str:
    if not items:
        return f"订单 {order_id or '该订单'} 没有商品明细。"
    pieces = []
    for item in items[:5]:
        name = str(item.get("name") or item.get("sku") or "商品")
        qty = item.get("quantity")
        price = item.get("unit_price_cents")
        detail = f"{name}"
        if qty is not None:
            detail += f" ×{qty}"
        if price is not None:
            detail += f"（单价 {format_yuan(price)}）"
        if item.get("customized"):
            detail += "，属定制商品"
        pieces.append(detail)
    prefix = f"订单 {order_id} 的商品明细：" if order_id else "商品明细："
    return prefix + "、".join(pieces) + "。"


def render_refunds(refunds: list[dict[str, Any]], order_id: str = "") -> str:
    subject = f"订单 {order_id}" if order_id else "该订单"
    if not refunds:
        return f"{subject}目前没有退款单，如需申请退款请告诉我。"
    lines = []
    for row in refunds[:5]:
        rid = row.get("refund_id") or "退款单"
        status = status_zh(row.get("stage") or row.get("status"), REFUND_STATUS_ZH)
        line = f"退款单 {rid} 当前{status}"
        if row.get("amount_cents") is not None:
            line += f"，金额 {format_yuan(row['amount_cents'])}"
        channel = row.get("arrival_channel")
        if channel:
            line += f"，退款渠道为{channel}"
        expected = row.get("expected_arrival")
        if expected:
            line += f"，预计 {expected} 到账"
        lines.append(line + "。")
    return " ".join(lines)


def render_shipment(data: dict[str, Any]) -> str:
    oid = data.get("order_id") or "该订单"
    tracking = data.get("tracking_no")
    events = data.get("events") or []
    if not events:
        return f"订单 {oid} 尚未出库，暂时没有物流轨迹。" + (
            f"运单号：{tracking}。" if tracking else ""
        )
    latest = events[-1]
    state = status_zh(latest.get("status"), SHIPMENT_STATUS_ZH)
    parts = [f"订单 {oid} 的最新物流状态为{state}"]
    if tracking:
        parts.append(f"{carrier_of(tracking)}运单号 {tracking}")
    if data.get("city"):
        parts.append(f"收货城市{data['city']}")
    return "，".join(parts) + "。"


def render_products(products: list[dict[str, Any]]) -> str:
    if not products:
        return "没有找到符合条件的商品。"
    pieces = []
    for p in products[:5]:
        name = str(p.get("name") or p.get("sku") or "商品")
        price = p.get("price_cents")
        stock = p.get("inventory")
        desc = f"{name}"
        if price is not None:
            desc += f"（{format_yuan(price)}"
            if stock is not None:
                desc += "，有货" if int(stock) > 0 else "，暂时缺货"
            desc += "）"
        pieces.append(desc)
    return "为你找到：" + "、".join(pieces) + "。"


def render_tool_result(tool_name: str, output: dict[str, Any]) -> str:
    """Render a structured tool payload into a deterministic Chinese sentence."""
    if not isinstance(output, dict):
        return ""
    if tool_name == "get_order":
        return render_order(output)
    if tool_name == "list_my_orders":
        orders = output.get("orders")
        return render_orders(orders) if isinstance(orders, list) else ""
    if tool_name == "get_order_items":
        return render_order_items(output.get("items") or [], str(output.get("order_id") or ""))
    if tool_name == "get_refund_status":
        return render_refunds(output.get("refunds") or [], str(output.get("order_id") or ""))
    if tool_name == "track_shipment":
        return render_shipment(output)
    if tool_name in {"search_products", "recommend_products"}:
        products = output.get("products")
        return render_products(products) if isinstance(products, list) else ""
    if tool_name == "get_product_detail":
        return render_products([output])
    if tool_name == "check_inventory":
        name = output.get("name") or output.get("sku") or "该商品"
        stock = output.get("inventory")
        return (
            f"{name}目前{'有货' if stock and int(stock) > 0 else '暂时缺货'}，库存 {stock} 件。"
            if stock is not None
            else ""
        )
    if tool_name == "get_coupon":
        coupons = output.get("coupons") or []
        return (
            "当前可参考的优惠券："
            + "；".join(f"{c.get('code')}（{c.get('desc')}）" for c in coupons[:4])
            + "。"
        )
    if tool_name == "get_warranty":
        return (
            f"商品 {output.get('sku')} 的保修期为 {output.get('warranty_months')} 个月。"
            f"{output.get('note', '')}"
        )
    if tool_name == "escalate_to_human":
        if output.get("deduped"):
            return (
                f"当前会话已有在途人工工单 {output.get('ticket_id')}，"
                "无需重复提交，坐席接单后将在本会话接管服务。"
            )
        position = output.get("position") or 1
        return (
            f"已为你创建人工工单 {output.get('ticket_id')}（{output.get('queue_label') or '人工队列'}），"
            f"当前排队第 {position} 位，坐席接单后会直接在对话中接管服务。"
        )
    if tool_name == "cancel_order":
        return f"订单 {output.get('order_id')} 已取消，未产生扣款或发货。"
    if tool_name == "create_refund_request":
        return (
            f"退款申请 {output.get('refund_id')} 已提交，当前为待审核状态，"
            "审核通过后会按原支付渠道退回，不代表已到账。"
        )
    if tool_name == "create_return_request":
        return (
            f"退货申请 {output.get('return_id')} 已提交，当前为待审核状态，"
            "请等待审核结果后再按指引寄回商品。"
        )
    if tool_name == "search_knowledge":
        chunks = output.get("chunks") or []
        if not chunks:
            return ""
        first = chunks[0]
        content = str(first.get("content") or "").strip()
        return f"根据资料《{first.get('title', '相关政策')}》：{content[:220]}"
    if output.get("error"):
        return f"查询未成功：{output['error']}。请稍后重试或转人工核实。"
    return ""


def render_fallback_answer(
    query: str, evidence: str, tool_text: str, tools: list | None = None
) -> str:
    """Complete, human-readable fallback when the LLM is unavailable.

    Never emits raw dictionary fields such as ``total_cents=29900``.
    """
    if tools:
        priority = {
            "get_refund_status": 0,
            "get_order": 1,
            "track_shipment": 2,
            "get_order_items": 3,
            "list_my_orders": 9,
        }
        ordered = sorted(
            (t for t in tools if t.success),
            key=lambda t: priority.get(t.name, 5),
        )
        sentences: list[str] = []
        for result in ordered:
            text = render_tool_result(result.name, result.output or {})
            if text and text not in sentences:
                sentences.append(text)
        if sentences:
            return " ".join(sentences[:2])
    if tool_text and tool_text != "(无)":
        try:
            rows = json.loads(tool_text)
        except (ValueError, TypeError):
            rows = []
        if isinstance(rows, list):
            sentences = []
            for row in rows:
                if not isinstance(row, dict) or not row.get("success"):
                    continue
                text = render_tool_result(str(row.get("name") or ""), row.get("output") or {})
                if text and text not in sentences:
                    sentences.append(text)
            if sentences:
                return " ".join(sentences[:3])
    if evidence and evidence != "(无检索结果)":
        snippet = evidence.split("\n", 2)[-1].strip()[:220]
        return f"根据资料：{snippet}。如需更精确答复，请补充订单号。"
    return "暂时无法基于现有信息给出可靠答复，请补充订单号或转人工核实。"
