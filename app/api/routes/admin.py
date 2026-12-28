"""Admin routes: introspection and business console backed by the shared domain."""

from __future__ import annotations

import hmac
import json
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.dependencies import get_container
from app.core.enums import OrderStatus
from app.core.exceptions import InvalidRequestError, UnauthorizedError
from app.core.ids import new_trace_id
from app.core.time import utcnow
from app.domain.order_policy import (
    ORDER_TRANSITIONS,
    PRODUCT_STATUSES,
    REFUND_STAGES,
    RETURN_TRANSITIONS,
    assert_order_transition,
    assert_refund_transition,
    assert_return_transition,
)
from app.domain.views import ORDER_STATUS_ZH, REFUND_STATUS_ZH, RETURN_STATUS_ZH
from app.repositories.models import (
    ActionProposalRow,
    AuditLogRow,
    HandoffTicketRow,
    OrderItemRow,
    OrderRow,
    ProductRow,
    RefundRow,
    ReturnRow,
    UserRow,
)
from app.repositories.order_repository import OrderRepository
from app.services.container import AppContainer
from app.skills.loader import load_skills

router = APIRouter(prefix="/admin", tags=["admin"])


async def require_admin(request: Request, container: AppContainer = Depends(get_container)) -> None:
    token = container.settings.admin_api_token.get_secret_value()
    if not token:
        if container.settings.app_env == "production":
            raise UnauthorizedError("admin API is disabled")
        return
    provided = request.headers.get("x-admin-token", "")
    if not hmac.compare_digest(provided, token):
        raise UnauthorizedError("invalid admin token")


def _iso(value: datetime | None) -> str:
    return value.isoformat() if value else ""


def _audit(session, action: str, payload: dict) -> None:
    session.add(
        AuditLogRow(
            trace_id=new_trace_id(),
            action=action,
            payload=json.dumps(payload, ensure_ascii=False),
        )
    )


@router.get("/tools", dependencies=[Depends(require_admin)])
async def list_tools(container: AppContainer = Depends(get_container)) -> dict:
    names = container.chat_service.registry.names()
    return {"tools": names, "count": len(names)}


@router.get("/skills", dependencies=[Depends(require_admin)])
async def list_skills() -> dict:
    return {"skills": load_skills()}


@router.get("/console-data", dependencies=[Depends(require_admin)])
async def console_data(
    user_id: str = Query(default="u_demo"),
    container: AppContainer = Depends(get_container),
) -> dict:
    """Single source of truth for the admin console and the chat Agent."""
    async with container.session_factory() as db:
        users = [
            {
                "user_id": u.user_id,
                "display_name": u.display_name,
                "phone_masked": u.phone_masked,
                "role": u.role,
            }
            for u in (await db.execute(select(UserRow).order_by(UserRow.user_id))).scalars().all()
        ]
        order_rows = (
            (
                await db.execute(
                    select(OrderRow)
                    .where(OrderRow.user_id == user_id)
                    .order_by(OrderRow.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        order_ids = [row.order_id for row in order_rows]
        item_rows = (
            (await db.execute(select(OrderItemRow).where(OrderItemRow.order_id.in_(order_ids))))
            .scalars()
            .all()
            if order_ids
            else []
        )
        items_by_order: dict[str, list[dict]] = {}
        for item in item_rows:
            items_by_order.setdefault(item.order_id, []).append(
                {
                    "sku": item.sku,
                    "name": item.name,
                    "quantity": item.quantity,
                    "unit_price_cents": item.unit_price_cents,
                    "customized": item.customized,
                }
            )
        orders = [
            {
                "order_id": row.order_id,
                "user_id": row.user_id,
                "status": row.status,
                "status_label": ORDER_STATUS_ZH.get(row.status, row.status),
                "total_cents": row.total_cents,
                "tracking_no": row.tracking_no or "",
                "receiver_city": row.receiver_city or "",
                "created_at": _iso(row.created_at),
                "items": items_by_order.get(row.order_id, []),
            }
            for row in order_rows
        ]
        refund_rows = (
            (
                await db.execute(
                    select(RefundRow)
                    .where(RefundRow.order_id.in_(order_ids))
                    .order_by(RefundRow.created_at.desc())
                )
            )
            .scalars()
            .all()
            if order_ids
            else []
        )
        refunds = [
            {
                "refund_id": r.refund_id,
                "order_id": r.order_id,
                "status": r.status,
                "stage": r.stage or r.status,
                "stage_label": REFUND_STATUS_ZH.get(r.stage or r.status, r.stage or r.status),
                "amount_cents": r.amount_cents,
                "reason": r.reason,
                "arrival_channel": r.arrival_channel or "原路退回",
                "expected_arrival": r.expected_arrival or "",
                "created_at": _iso(r.created_at),
            }
            for r in refund_rows
        ]
        return_rows = (
            (
                await db.execute(
                    select(ReturnRow)
                    .where(ReturnRow.order_id.in_(order_ids))
                    .order_by(ReturnRow.created_at.desc())
                )
            )
            .scalars()
            .all()
            if order_ids
            else []
        )
        returns = [
            {
                "return_id": r.return_id,
                "order_id": r.order_id,
                "status": r.status,
                "status_label": RETURN_STATUS_ZH.get(r.status, r.status),
                "reason": r.reason,
                "logistics_no": r.logistics_no or "",
                "created_at": _iso(r.created_at),
            }
            for r in return_rows
        ]
        products = [
            {
                "sku": p.sku,
                "name": p.name,
                "category": p.category,
                "price_cents": p.price_cents,
                "inventory": p.inventory,
                "status": p.status or "on_shelf",
                "warranty_months": p.warranty_months or 12,
                "description": p.description or "",
                "specs": p.specs or "",
            }
            for p in (await db.execute(select(ProductRow).order_by(ProductRow.sku))).scalars().all()
        ]
        proposals = [
            {
                "action_id": p.action_id,
                "user_id": p.user_id,
                "tool_name": p.tool_name,
                "risk": p.risk,
                "status": p.status,
                "arguments": p.arguments_json,
                "created_at": _iso(p.created_at),
            }
            for p in (
                await db.execute(
                    select(ActionProposalRow)
                    .order_by(ActionProposalRow.created_at.desc())
                    .limit(30)
                )
            )
            .scalars()
            .all()
        ]
        tickets = [
            {
                "ticket_id": t.ticket_id,
                "user_id": t.user_id,
                "status": t.status,
                "reason": t.reason,
                "created_at": _iso(t.created_at),
            }
            for t in (
                await db.execute(
                    select(HandoffTicketRow).order_by(HandoffTicketRow.created_at.desc()).limit(30)
                )
            )
            .scalars()
            .all()
        ]
        audits = [
            {
                "id": a.id,
                "action": a.action,
                "payload": a.payload,
                "created_at": _iso(a.created_at),
            }
            for a in (
                await db.execute(select(AuditLogRow).order_by(AuditLogRow.id.desc()).limit(50))
            )
            .scalars()
            .all()
        ]
    return {
        "current_user": user_id,
        "users": users,
        "orders": orders,
        "refunds": refunds,
        "returns": returns,
        "products": products,
        "proposals": proposals,
        "tickets": tickets,
        "audit_logs": audits,
        "status_labels": {
            "orders": ORDER_STATUS_ZH,
            "refunds": REFUND_STATUS_ZH,
            "returns": RETURN_STATUS_ZH,
        },
        "transitions": {
            "orders": {k: sorted(v) for k, v in ORDER_TRANSITIONS.items()},
            "refunds": list(REFUND_STAGES),
            "returns": sorted(RETURN_TRANSITIONS),
        },
    }


class OrderStatusInput(BaseModel):
    status: str
    user_id: str = "u_demo"


class CreateRefundInput(BaseModel):
    reason: str = Field(default="管理端登记退款", min_length=1, max_length=200)
    arrival_channel: str = Field(default="原路退回", max_length=32)
    expected_arrival: str = Field(default="审核通过后 1-3 个工作日", max_length=64)
    user_id: str = "u_demo"


class RefundStageInput(BaseModel):
    stage: str
    restore_status: str | None = None
    user_id: str = "u_demo"


class ReturnStageInput(BaseModel):
    stage: str
    logistics_no: str = ""
    user_id: str = "u_demo"


class ProductUpdateInput(BaseModel):
    inventory: int | None = Field(default=None, ge=0)
    status: str | None = None
    price_cents: int | None = Field(default=None, ge=0)
    description: str | None = None
    specs: str | None = None
    user_id: str = "u_demo"


@router.post("/orders/{order_id}/status", dependencies=[Depends(require_admin)])
async def set_order_status(
    order_id: str,
    body: OrderStatusInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        repo = OrderRepository(db)
        order = await repo.get_visible_order(order_id, body.user_id)
        assert_order_transition(order.status.value, body.status)
        await repo.update_status(order_id, OrderStatus(body.status))
        _audit(
            db,
            "admin_order_status",
            {"order_id": order_id, "from": order.status.value, "to": body.status},
        )
        await db.commit()
    return {"order_id": order_id, "status": body.status}


@router.post("/orders/{order_id}/refunds", dependencies=[Depends(require_admin)])
async def create_admin_refund(
    order_id: str,
    body: CreateRefundInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        repo = OrderRepository(db)
        await repo.get_visible_order(order_id, body.user_id)
        result = await repo.create_refund(
            order_id=order_id, reason=body.reason, trace_id=new_trace_id()
        )
        row = await db.get(RefundRow, result["refund_id"])
        if row is not None:
            row.arrival_channel = body.arrival_channel
            row.expected_arrival = body.expected_arrival
            row.stage = "requested"
        _audit(db, "admin_create_refund", {"order_id": order_id, **result})
        await db.commit()
    return result


@router.post("/refunds/{refund_id}/stage", dependencies=[Depends(require_admin)])
async def set_refund_stage(
    refund_id: str,
    body: RefundStageInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        repo = OrderRepository(db)
        row = await db.get(RefundRow, refund_id)
        if row is None:
            raise InvalidRequestError(f"refund not found: {refund_id}")
        await repo.get_visible_order(row.order_id, body.user_id)
        current = row.stage or row.status
        assert_refund_transition(current, body.stage)
        row.stage = body.stage
        row.status = body.stage
        row.updated_at = utcnow()
        order = await repo.get_order(row.order_id)
        if order is not None:
            if body.stage == "paid_out":
                await repo.update_status(row.order_id, OrderStatus.REFUNDED)
            elif body.stage == "rejected" and body.restore_status:
                await repo.update_status(row.order_id, OrderStatus(body.restore_status))
            elif body.stage == "rejected" and order.status.value == "refunding":
                await repo.update_status(row.order_id, OrderStatus.DELIVERED)
        _audit(
            db,
            "admin_refund_stage",
            {"refund_id": refund_id, "from": current, "to": body.stage},
        )
        await db.commit()
    return {"refund_id": refund_id, "stage": body.stage}


@router.post("/returns/{return_id}/stage", dependencies=[Depends(require_admin)])
async def set_return_stage(
    return_id: str,
    body: ReturnStageInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        repo = OrderRepository(db)
        row = await db.get(ReturnRow, return_id)
        if row is None:
            raise InvalidRequestError(f"return not found: {return_id}")
        await repo.get_visible_order(row.order_id, body.user_id)
        assert_return_transition(row.status, body.stage)
        row.status = body.stage
        if body.logistics_no:
            row.logistics_no = body.logistics_no
        _audit(db, "admin_return_stage", {"return_id": return_id, "to": body.stage})
        await db.commit()
    return {"return_id": return_id, "stage": body.stage}


@router.post("/products/{sku}", dependencies=[Depends(require_admin)])
async def update_product(
    sku: str,
    body: ProductUpdateInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        row = await db.get(ProductRow, sku)
        if row is None:
            raise InvalidRequestError(f"product not found: {sku}")
        changed: dict[str, object] = {}
        if body.inventory is not None:
            row.inventory = body.inventory
            changed["inventory"] = body.inventory
        if body.status is not None:
            if body.status not in PRODUCT_STATUSES:
                raise InvalidRequestError(f"invalid product status: {body.status}")
            row.status = body.status
            changed["status"] = body.status
        if body.price_cents is not None:
            row.price_cents = body.price_cents
            changed["price_cents"] = body.price_cents
        if body.description is not None:
            row.description = body.description
            changed["description"] = body.description
        if body.specs is not None:
            row.specs = body.specs
            changed["specs"] = body.specs
        _audit(db, "admin_update_product", {"sku": sku, **changed})
        await db.commit()
    return {"sku": sku, **changed}
