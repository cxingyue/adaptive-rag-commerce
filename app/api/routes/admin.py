"""Admin API: full CRUD for users, products, orders, refunds and returns.

All writes go through the shared domain state machine and record an audit log,
so the admin console and the chat Agent always operate on the same ledger.
"""

from __future__ import annotations

import hmac
import json
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.api.dependencies import get_container
from app.core.enums import OrderStatus
from app.core.exceptions import InvalidRequestError, UnauthorizedError
from app.core.ids import new_trace_id
from app.core.time import utcnow
from app.domain.order_policy import (
    PRODUCT_STATUSES,
    assert_can_create_refund,
    assert_can_create_return,
    assert_order_transition,
    assert_refund_transition,
    assert_return_transition,
    status_guide,
)
from app.domain.views import ORDER_STATUS_ZH, REFUND_STATUS_ZH, RETURN_STATUS_ZH
from app.repositories.handoff_repository import HandoffTicketRepository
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
from app.services.container import AppContainer
from app.services.handoff_service import HandoffService
from app.skills.loader import load_skills

router = APIRouter(prefix="/admin", tags=["admin"])


# ---------------------------- Request schemas ----------------------------


class UserCreateInput(BaseModel):
    user_id: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    display_name: str = Field(min_length=1, max_length=64)
    phone_masked: str = Field(default="", max_length=32)
    role: str = Field(default="customer", max_length=16)


class UserUpdateInput(BaseModel):
    display_name: str | None = None
    phone_masked: str | None = None
    role: str | None = None


class ProductCreateInput(BaseModel):
    sku: str = Field(min_length=2, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=128)
    category: str = Field(min_length=1, max_length=64)
    price_cents: int = Field(ge=0)
    inventory: int = Field(default=0, ge=0)
    tags: str = Field(default="", max_length=256)
    description: str = Field(default="", max_length=1000)
    status: str = Field(default="on_shelf")
    warranty_months: int = Field(default=12, ge=0)
    specs: str = Field(default="", max_length=1000)


class ProductUpdateInput(BaseModel):
    name: str | None = None
    category: str | None = None
    price_cents: int | None = Field(default=None, ge=0)
    inventory: int | None = Field(default=None, ge=0)
    tags: str | None = None
    description: str | None = None
    status: str | None = None
    warranty_months: int | None = Field(default=None, ge=0)
    specs: str | None = None
    user_id: str = ""


class OrderLineInput(BaseModel):
    sku: str
    quantity: int = Field(ge=1, le=99)
    customized: bool | None = None


class OrderCreateInput(BaseModel):
    order_id: str | None = None
    user_id: str
    status: str = Field(default="created")
    items: list[OrderLineInput] = Field(min_length=1)
    tracking_no: str = Field(default="")
    receiver_city: str = Field(default="")


class OrderUpdateInput(BaseModel):
    user_id: str | None = None
    status: str | None = None
    tracking_no: str | None = None
    receiver_city: str | None = None
    items: list[OrderLineInput] | None = None


class OrderStatusInput(BaseModel):
    status: str
    user_id: str = ""


class CreateRefundInput(BaseModel):
    reason: str = Field(default="管理端登记退款", min_length=1, max_length=200)
    arrival_channel: str = Field(default="原路退回", max_length=32)
    expected_arrival: str = Field(default="审核通过后 1-3 个工作日", max_length=64)
    user_id: str = ""


class RefundCreateInput(BaseModel):
    order_id: str
    amount_cents: int | None = Field(default=None, ge=0)
    reason: str = Field(default="申请退款", min_length=1, max_length=200)
    stage: str = Field(default="requested")
    arrival_channel: str = Field(default="原路退回", max_length=32)
    expected_arrival: str = Field(default="审核通过后 1-3 个工作日", max_length=64)


class RefundUpdateInput(BaseModel):
    amount_cents: int | None = Field(default=None, ge=0)
    reason: str | None = None
    arrival_channel: str | None = None
    expected_arrival: str | None = None


class RefundStageInput(BaseModel):
    stage: str
    restore_status: str | None = None
    user_id: str = ""


class ReturnCreateInput(BaseModel):
    order_id: str
    reason: str = Field(default="申请退货", min_length=1, max_length=200)
    stage: str = Field(default="requested")
    logistics_no: str = Field(default="", max_length=64)
    refund_id: str = Field(default="", max_length=32)


class ReturnUpdateInput(BaseModel):
    reason: str | None = None
    logistics_no: str | None = None
    refund_id: str | None = None


class ReturnStageInput(BaseModel):
    stage: str
    logistics_no: str = ""
    user_id: str = ""


# ---------------------------- Common helpers ----------------------------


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


async def _has_active_aftersale(session, order_id: str, *, exclude_return_id: str = "") -> bool:
    active_refund = any(
        (r.stage or r.status) in {"requested", "reviewing", "approved"}
        for r in (await session.execute(select(RefundRow).where(RefundRow.order_id == order_id)))
        .scalars()
        .all()
    )
    active_return = any(
        r.status in {"requested", "reviewing", "approved", "shipped", "received"}
        for r in (await session.execute(select(ReturnRow).where(ReturnRow.order_id == order_id)))
        .scalars()
        .all()
        if r.return_id != exclude_return_id
    )
    return active_refund or active_return


async def _sync_order_timestamps(row: OrderRow, status: str) -> None:
    now = utcnow()
    if status in {"paid", "shipped", "delivered", "refunding", "refunded", "completed"}:
        row.paid_at = row.paid_at or now
    if status in {"shipped", "delivered", "refunding", "refunded", "completed"}:
        row.shipped_at = row.shipped_at or now
    if status in {"delivered", "refunding", "refunded", "completed"}:
        row.delivered_at = row.delivered_at or now


def _next_order_id(existing: set[str]) -> str:
    num = 10001
    while f"ORD{num}" in existing:
        num += 1
    return f"ORD{num}"


def _new_aftersale_id(prefix: str, existing: set[str]) -> str:
    while True:
        value = f"{prefix}{new_trace_id()[3:11].upper()}"
        if value not in existing:
            return value


async def _resolve_order_lines(
    db, order_id: str, lines: list[OrderLineInput]
) -> tuple[list[OrderItemRow], int]:
    resolved: list[OrderItemRow] = []
    total = 0
    for line in lines:
        product = await db.get(ProductRow, line.sku)
        if product is None:
            raise InvalidRequestError(f"product not found: {line.sku}")
        customized = (
            line.customized
            if line.customized is not None
            else ("定制" in product.name or "定制" in (product.tags or ""))
        )
        total += product.price_cents * line.quantity
        resolved.append(
            OrderItemRow(
                order_id=order_id,
                sku=product.sku,
                name=product.name,
                quantity=line.quantity,
                unit_price_cents=product.price_cents,
                customized=customized,
            )
        )
    return resolved, total


@router.get("/tools", dependencies=[Depends(require_admin)])
async def list_tools(container: AppContainer = Depends(get_container)) -> dict:
    names = container.chat_service.registry.names()
    return {"tools": names, "count": len(names)}


@router.get("/skills", dependencies=[Depends(require_admin)])
async def list_skills() -> dict:
    return {"skills": load_skills()}


@router.get("/status-guide", dependencies=[Depends(require_admin)])
async def get_status_guide() -> dict:
    return status_guide()


@router.get("/console-data", dependencies=[Depends(require_admin)])
async def console_data(
    user_id: str = Query(default=""),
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
                "created_at": _iso(u.created_at),
            }
            for u in (await db.execute(select(UserRow).order_by(UserRow.user_id))).scalars().all()
        ]
        order_q = select(OrderRow).order_by(OrderRow.created_at.desc())
        if user_id:
            order_q = order_q.where(OrderRow.user_id == user_id)
        order_rows = (await db.execute(order_q)).scalars().all()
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
                "return_ids": [t.return_id for t in return_rows if t.refund_id == r.refund_id],
                "created_at": _iso(r.created_at),
            }
            for r in refund_rows
        ]
        returns = [
            {
                "return_id": r.return_id,
                "order_id": r.order_id,
                "status": r.status,
                "status_label": RETURN_STATUS_ZH.get(r.status, r.status),
                "reason": r.reason,
                "logistics_no": r.logistics_no or "",
                "refund_id": r.refund_id or "",
                "created_at": _iso(r.created_at),
            }
            for r in return_rows
        ]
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
                "paid_at": _iso(row.paid_at),
                "shipped_at": _iso(row.shipped_at),
                "delivered_at": _iso(row.delivered_at),
                "items": items_by_order.get(row.order_id, []),
                "refund_ids": [r["refund_id"] for r in refunds if r["order_id"] == row.order_id],
                "return_ids": [t["return_id"] for t in returns if t["order_id"] == row.order_id],
            }
            for row in order_rows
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
                "tags": p.tags or "",
                "description": p.description or "",
                "specs": p.specs or "",
                "image_url": f"/products/{p.sku}.svg",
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
        handoff = HandoffService(db)
        ticket_repo = HandoffTicketRepository(db)
        tickets = [
            await handoff.admin_view(ticket_repo.to_model(t))
            for t in (
                await db.execute(
                    select(HandoffTicketRow).order_by(HandoffTicketRow.created_at.desc()).limit(100)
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
                await db.execute(select(AuditLogRow).order_by(AuditLogRow.id.desc()).limit(80))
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
        "guide": status_guide(),
    }


# ---------------------------- Users CRUD ----------------------------


@router.post("/users", status_code=201, dependencies=[Depends(require_admin)])
async def create_user(
    body: UserCreateInput, container: AppContainer = Depends(get_container)
) -> dict:
    async with container.session_factory() as db:
        if await db.get(UserRow, body.user_id) is not None:
            raise InvalidRequestError(f"user already exists: {body.user_id}")
        db.add(UserRow(**body.model_dump()))
        _audit(db, "admin_create_user", body.model_dump())
        await db.commit()
    return body.model_dump()


@router.put("/users/{user_id}", dependencies=[Depends(require_admin)])
async def update_user(
    user_id: str,
    body: UserUpdateInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    changes = body.model_dump(exclude_none=True)
    async with container.session_factory() as db:
        row = await db.get(UserRow, user_id)
        if row is None:
            raise InvalidRequestError(f"user not found: {user_id}")
        for key, value in changes.items():
            setattr(row, key, value)
        _audit(db, "admin_update_user", {"user_id": user_id, **changes})
        await db.commit()
    return {"user_id": user_id, **changes}


@router.delete("/users/{user_id}", dependencies=[Depends(require_admin)])
async def delete_user(user_id: str, container: AppContainer = Depends(get_container)) -> dict:
    async with container.session_factory() as db:
        row = await db.get(UserRow, user_id)
        if row is None:
            raise InvalidRequestError(f"user not found: {user_id}")
        has_orders = (
            await db.execute(select(OrderRow.order_id).where(OrderRow.user_id == user_id).limit(1))
        ).first()
        if has_orders:
            raise InvalidRequestError("该用户下仍有订单，请先删除或转移订单后再删除用户")
        await db.delete(row)
        _audit(db, "admin_delete_user", {"user_id": user_id})
        await db.commit()
    return {"deleted": user_id}


# ---------------------------- Products CRUD ----------------------------


@router.post("/products", status_code=201, dependencies=[Depends(require_admin)])
async def create_product(
    body: ProductCreateInput, container: AppContainer = Depends(get_container)
) -> dict:
    if body.status not in PRODUCT_STATUSES:
        raise InvalidRequestError(f"invalid product status: {body.status}")
    async with container.session_factory() as db:
        if await db.get(ProductRow, body.sku) is not None:
            raise InvalidRequestError(f"product already exists: {body.sku}")
        db.add(ProductRow(**body.model_dump()))
        _audit(db, "admin_create_product", body.model_dump())
        await db.commit()
    return body.model_dump()


@router.put("/products/{sku}", dependencies=[Depends(require_admin)])
async def update_product(
    sku: str,
    body: ProductUpdateInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    changes = body.model_dump(exclude_none=True, exclude={"user_id"})
    if changes.get("status") and changes["status"] not in PRODUCT_STATUSES:
        raise InvalidRequestError(f"invalid product status: {changes['status']}")
    async with container.session_factory() as db:
        row = await db.get(ProductRow, sku)
        if row is None:
            raise InvalidRequestError(f"product not found: {sku}")
        for key, value in changes.items():
            setattr(row, key, value)
        _audit(db, "admin_update_product", {"sku": sku, **changes})
        await db.commit()
    return {"sku": sku, **changes}


@router.post("/products/{sku}", dependencies=[Depends(require_admin)])
async def legacy_update_product(
    sku: str,
    body: ProductUpdateInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    return await update_product(sku, body, container)


@router.delete("/products/{sku}", dependencies=[Depends(require_admin)])
async def delete_product(sku: str, container: AppContainer = Depends(get_container)) -> dict:
    async with container.session_factory() as db:
        row = await db.get(ProductRow, sku)
        if row is None:
            raise InvalidRequestError(f"product not found: {sku}")
        await db.delete(row)
        _audit(db, "admin_delete_product", {"sku": sku, "name": row.name})
        await db.commit()
    return {"deleted": sku}


# ---------------------------- Orders CRUD ----------------------------


@router.post("/orders", status_code=201, dependencies=[Depends(require_admin)])
async def create_order(
    body: OrderCreateInput, container: AppContainer = Depends(get_container)
) -> dict:
    if body.status not in ORDER_STATUS_ZH:
        raise InvalidRequestError(f"invalid order status: {body.status}")
    async with container.session_factory() as db:
        if await db.get(UserRow, body.user_id) is None:
            raise InvalidRequestError(f"user not found: {body.user_id}")
        existing_ids = set((await db.execute(select(OrderRow.order_id))).scalars().all())
        order_id = body.order_id or _next_order_id(existing_ids)
        if order_id in existing_ids:
            raise InvalidRequestError(f"order already exists: {order_id}")
        lines, total = await _resolve_order_lines(db, order_id, body.items)
        order = OrderRow(
            order_id=order_id,
            user_id=body.user_id,
            status=body.status,
            total_cents=total,
            tracking_no=body.tracking_no or None,
            receiver_city=body.receiver_city or None,
            created_at=utcnow(),
        )
        await _sync_order_timestamps(order, body.status)
        db.add(order)
        db.add_all(lines)
        _audit(
            db,
            "admin_create_order",
            {
                "order_id": order_id,
                "user_id": body.user_id,
                "status": body.status,
                "total_cents": total,
            },
        )
        await db.commit()
    return {"order_id": order_id, "status": body.status, "total_cents": total}


@router.put("/orders/{order_id}", dependencies=[Depends(require_admin)])
async def update_order(
    order_id: str,
    body: OrderUpdateInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        row = await db.get(OrderRow, order_id)
        if row is None:
            raise InvalidRequestError(f"order not found: {order_id}")
        changes: dict[str, object] = {}
        if body.user_id is not None:
            if await db.get(UserRow, body.user_id) is None:
                raise InvalidRequestError(f"user not found: {body.user_id}")
            row.user_id = body.user_id
            changes["user_id"] = body.user_id
        if body.status is not None:
            if body.status not in ORDER_STATUS_ZH:
                raise InvalidRequestError(f"invalid order status: {body.status}")
            assert_order_transition(row.status, body.status)
            row.status = body.status
            await _sync_order_timestamps(row, body.status)
            changes["status"] = body.status
        if body.tracking_no is not None:
            row.tracking_no = body.tracking_no or None
            changes["tracking_no"] = row.tracking_no
        if body.receiver_city is not None:
            row.receiver_city = body.receiver_city or None
            changes["receiver_city"] = row.receiver_city
        if body.items is not None:
            lines, total = await _resolve_order_lines(db, order_id, body.items)
            await db.execute(delete(OrderItemRow).where(OrderItemRow.order_id == order_id))
            db.add_all(lines)
            row.total_cents = total
            changes["total_cents"] = total
        _audit(db, "admin_update_order", {"order_id": order_id, **changes})
        await db.commit()
    return {"order_id": order_id, **changes}


@router.delete("/orders/{order_id}", dependencies=[Depends(require_admin)])
async def delete_order(order_id: str, container: AppContainer = Depends(get_container)) -> dict:
    async with container.session_factory() as db:
        row = await db.get(OrderRow, order_id)
        if row is None:
            raise InvalidRequestError(f"order not found: {order_id}")
        await db.execute(delete(OrderItemRow).where(OrderItemRow.order_id == order_id))
        await db.execute(delete(RefundRow).where(RefundRow.order_id == order_id))
        await db.execute(delete(ReturnRow).where(ReturnRow.order_id == order_id))
        await db.delete(row)
        _audit(db, "admin_delete_order", {"order_id": order_id})
        await db.commit()
    return {"deleted": order_id}


@router.post("/orders/{order_id}/status", dependencies=[Depends(require_admin)])
async def set_order_status(
    order_id: str,
    body: OrderStatusInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        row = await db.get(OrderRow, order_id)
        if row is None:
            raise InvalidRequestError(f"order not found: {order_id}")
        assert_order_transition(row.status, body.status)
        before = row.status
        row.status = body.status
        await _sync_order_timestamps(row, body.status)
        _audit(
            db,
            "admin_order_status",
            {"order_id": order_id, "from": before, "to": body.status},
        )
        await db.commit()
    return {"order_id": order_id, "status": body.status}


# ---------------------------- Refunds CRUD ----------------------------


@router.post("/refunds", status_code=201, dependencies=[Depends(require_admin)])
async def create_refund(
    body: RefundCreateInput, container: AppContainer = Depends(get_container)
) -> dict:
    if body.stage not in REFUND_STATUS_ZH:
        raise InvalidRequestError(f"invalid refund stage: {body.stage}")
    async with container.session_factory() as db:
        order = await db.get(OrderRow, body.order_id)
        if order is None:
            raise InvalidRequestError(f"order not found: {body.order_id}")
        assert_can_create_refund(order.status)
        amount = body.amount_cents if body.amount_cents is not None else order.total_cents
        if amount > order.total_cents:
            raise InvalidRequestError("退款金额不能超过订单实付金额")
        existing_ids = set((await db.execute(select(RefundRow.refund_id))).scalars().all())
        refund_id = _new_aftersale_id("RF", existing_ids)
        db.add(
            RefundRow(
                refund_id=refund_id,
                order_id=order.order_id,
                status=body.stage,
                stage=body.stage,
                amount_cents=amount,
                reason=body.reason,
                arrival_channel=body.arrival_channel,
                expected_arrival=body.expected_arrival,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
        if body.stage in {"requested", "reviewing", "approved"} and order.status != "refunding":
            order.status = OrderStatus.REFUNDING.value
        _audit(
            db,
            "admin_create_refund",
            {"refund_id": refund_id, "order_id": order.order_id, "amount_cents": amount},
        )
        await db.commit()
    return {
        "refund_id": refund_id,
        "order_id": body.order_id,
        "stage": body.stage,
        "amount_cents": amount,
    }


@router.post("/orders/{order_id}/refunds", dependencies=[Depends(require_admin)])
async def legacy_create_admin_refund(
    order_id: str,
    body: CreateRefundInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    return await create_refund(
        RefundCreateInput(
            order_id=order_id,
            reason=body.reason,
            arrival_channel=body.arrival_channel,
            expected_arrival=body.expected_arrival,
        ),
        container,
    )


@router.put("/refunds/{refund_id}", dependencies=[Depends(require_admin)])
async def update_refund(
    refund_id: str,
    body: RefundUpdateInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    changes = body.model_dump(exclude_none=True)
    async with container.session_factory() as db:
        row = await db.get(RefundRow, refund_id)
        if row is None:
            raise InvalidRequestError(f"refund not found: {refund_id}")
        if changes.get("amount_cents") is not None:
            order = await db.get(OrderRow, row.order_id)
            if order and changes["amount_cents"] > order.total_cents:
                raise InvalidRequestError("退款金额不能超过订单实付金额")
        for key, value in changes.items():
            setattr(row, key, value)
        row.updated_at = utcnow()
        _audit(db, "admin_update_refund", {"refund_id": refund_id, **changes})
        await db.commit()
    return {"refund_id": refund_id, **changes}


@router.delete("/refunds/{refund_id}", dependencies=[Depends(require_admin)])
async def delete_refund(refund_id: str, container: AppContainer = Depends(get_container)) -> dict:
    async with container.session_factory() as db:
        row = await db.get(RefundRow, refund_id)
        if row is None:
            raise InvalidRequestError(f"refund not found: {refund_id}")
        order_id = row.order_id
        await db.execute(delete(ReturnRow).where(ReturnRow.refund_id == refund_id))
        await db.delete(row)
        order = await db.get(OrderRow, order_id)
        if order and order.status == "refunding" and not await _has_active_aftersale(db, order_id):
            order.status = OrderStatus.DELIVERED.value
        _audit(db, "admin_delete_refund", {"refund_id": refund_id, "order_id": order_id})
        await db.commit()
    return {"deleted": refund_id}


@router.post("/refunds/{refund_id}/stage", dependencies=[Depends(require_admin)])
async def set_refund_stage(
    refund_id: str,
    body: RefundStageInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        row = await db.get(RefundRow, refund_id)
        if row is None:
            raise InvalidRequestError(f"refund not found: {refund_id}")
        current = row.stage or row.status
        assert_refund_transition(current, body.stage)
        row.stage = body.stage
        row.status = body.stage
        row.updated_at = utcnow()
        order = await db.get(OrderRow, row.order_id)
        if order is not None:
            if body.stage == "paid_out":
                order.status = OrderStatus.REFUNDED.value
                await _sync_order_timestamps(order, order.status)
            elif body.stage == "rejected" and not await _has_active_aftersale(db, row.order_id):
                target = body.restore_status or (
                    "delivered" if order.status == "refunding" else order.status
                )
                assert_order_transition(order.status, target)
                order.status = target
        _audit(
            db,
            "admin_refund_stage",
            {"refund_id": refund_id, "from": current, "to": body.stage},
        )
        await db.commit()
    return {"refund_id": refund_id, "stage": body.stage}


# ---------------------------- Returns CRUD ----------------------------


@router.post("/returns", status_code=201, dependencies=[Depends(require_admin)])
async def create_return(
    body: ReturnCreateInput, container: AppContainer = Depends(get_container)
) -> dict:
    if body.stage not in RETURN_STATUS_ZH:
        raise InvalidRequestError(f"invalid return stage: {body.stage}")
    async with container.session_factory() as db:
        order = await db.get(OrderRow, body.order_id)
        if order is None:
            raise InvalidRequestError(f"order not found: {body.order_id}")
        assert_can_create_return(order.status)
        if body.refund_id:
            linked = await db.get(RefundRow, body.refund_id)
            if linked is None or linked.order_id != body.order_id:
                raise InvalidRequestError("关联退款单不存在或不属于该订单")
        existing_ids = set((await db.execute(select(ReturnRow.return_id))).scalars().all())
        return_id = _new_aftersale_id("RT", existing_ids)
        db.add(
            ReturnRow(
                return_id=return_id,
                order_id=order.order_id,
                status=body.stage,
                reason=body.reason,
                logistics_no=body.logistics_no,
                refund_id=body.refund_id,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
        if body.stage in {"requested", "reviewing", "approved", "shipped", "received"}:
            order.status = OrderStatus.REFUNDING.value
        _audit(db, "admin_create_return", {"return_id": return_id, "order_id": order.order_id})
        await db.commit()
    return {"return_id": return_id, "order_id": body.order_id, "stage": body.stage}


@router.put("/returns/{return_id}", dependencies=[Depends(require_admin)])
async def update_return(
    return_id: str,
    body: ReturnUpdateInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    changes = body.model_dump(exclude_none=True)
    async with container.session_factory() as db:
        row = await db.get(ReturnRow, return_id)
        if row is None:
            raise InvalidRequestError(f"return not found: {return_id}")
        if changes.get("refund_id"):
            linked = await db.get(RefundRow, changes["refund_id"])
            if linked is None or linked.order_id != row.order_id:
                raise InvalidRequestError("关联退款单不存在或不属于该订单")
        for key, value in changes.items():
            setattr(row, key, value)
        row.updated_at = utcnow()
        _audit(db, "admin_update_return", {"return_id": return_id, **changes})
        await db.commit()
    return {"return_id": return_id, **changes}


@router.delete("/returns/{return_id}", dependencies=[Depends(require_admin)])
async def delete_return(return_id: str, container: AppContainer = Depends(get_container)) -> dict:
    async with container.session_factory() as db:
        row = await db.get(ReturnRow, return_id)
        if row is None:
            raise InvalidRequestError(f"return not found: {return_id}")
        order_id = row.order_id
        await db.delete(row)
        order = await db.get(OrderRow, order_id)
        if order and order.status == "refunding" and not await _has_active_aftersale(db, order_id):
            order.status = OrderStatus.DELIVERED.value
        _audit(db, "admin_delete_return", {"return_id": return_id, "order_id": order_id})
        await db.commit()
    return {"deleted": return_id}


@router.post("/returns/{return_id}/stage", dependencies=[Depends(require_admin)])
async def set_return_stage(
    return_id: str,
    body: ReturnStageInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        row = await db.get(ReturnRow, return_id)
        if row is None:
            raise InvalidRequestError(f"return not found: {return_id}")
        assert_return_transition(row.status, body.stage)
        row.status = body.stage
        if body.logistics_no:
            row.logistics_no = body.logistics_no
        row.updated_at = utcnow()
        order = await db.get(OrderRow, row.order_id)
        linked = await db.get(RefundRow, row.refund_id) if row.refund_id else None
        if body.stage == "completed" and linked is not None:
            if linked.status != "paid_out":
                linked.stage = "paid_out"
                linked.status = "paid_out"
                linked.updated_at = utcnow()
                _audit(
                    db,
                    "admin_refund_stage",
                    {
                        "refund_id": linked.refund_id,
                        "trigger": "return_completed",
                        "to": "paid_out",
                    },
                )
            if order is not None:
                order.status = OrderStatus.REFUNDED.value
                await _sync_order_timestamps(order, order.status)
        elif body.stage == "rejected" and order is not None:
            if not await _has_active_aftersale(db, row.order_id, exclude_return_id=return_id):
                target = "delivered" if order.status == "refunding" else order.status
                assert_order_transition(order.status, target)
                order.status = target
        _audit(db, "admin_return_stage", {"return_id": return_id, "to": body.stage})
        await db.commit()
    return {"return_id": return_id, "stage": body.stage}


# ---------------------------- Handoff seat desk ----------------------------


class TicketClaimInput(BaseModel):
    assignee: str = Field(default="坐席", max_length=64)


class TicketAssignInput(BaseModel):
    assignee: str = Field(min_length=1, max_length=64)


class TicketReplyInput(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


class TicketStatusInput(BaseModel):
    status: str = Field(pattern="^(queued|claimed|reopened|resolved|closed|cancelled)$")
    resolution: str | None = Field(default=None, max_length=1000)
    agent_note: str | None = Field(default=None, max_length=1000)
    assignee: str | None = Field(default=None, max_length=64)


@router.get("/tickets", dependencies=[Depends(require_admin)], response_model=list[dict])
async def list_handoff_tickets(
    status: str | None = None,
    queue: str | None = None,
    priority: str | None = None,
    assignee: str | None = None,
    limit: int = 100,
    container: AppContainer = Depends(get_container),
) -> list[dict]:
    async with container.session_factory() as db:
        service = HandoffService(db)
        tickets = await HandoffTicketRepository(db).list(
            status=status, queue=queue, priority=priority, assignee=assignee, limit=limit
        )
        return [await service.admin_view(t) for t in tickets]


@router.get("/tickets/{ticket_id}", dependencies=[Depends(require_admin)], response_model=dict)
async def get_handoff_ticket(
    ticket_id: str,
    container: AppContainer = Depends(get_container),
) -> dict:
    from app.repositories.session_repository import SessionRepository

    async with container.session_factory() as db:
        service = HandoffService(db)
        ticket = await HandoffTicketRepository(db).get(ticket_id)
        if ticket is None:
            raise InvalidRequestError("工单不存在")
        view = await service.admin_view(ticket)
        messages = await SessionRepository(db).recent_messages(ticket.session_id, limit=20)
        view["preview"] = [f"{m.role}: {m.content[:220]}" for m in messages]
        return view


@router.post(
    "/tickets/{ticket_id}/claim", dependencies=[Depends(require_admin)], response_model=dict
)
async def claim_handoff_ticket(
    ticket_id: str,
    body: TicketClaimInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        ticket = await HandoffService(db).claim(ticket_id, body.assignee)
        await db.commit()
        return await HandoffService(db).admin_view(ticket)


@router.post(
    "/tickets/{ticket_id}/assign", dependencies=[Depends(require_admin)], response_model=dict
)
async def assign_handoff_ticket(
    ticket_id: str,
    body: TicketAssignInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        ticket = await HandoffService(db).assign(ticket_id, body.assignee)
        await db.commit()
        return await HandoffService(db).admin_view(ticket)


@router.post(
    "/tickets/{ticket_id}/reply", dependencies=[Depends(require_admin)], response_model=dict
)
async def reply_handoff_ticket(
    ticket_id: str,
    body: TicketReplyInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        ticket, message = await HandoffService(db).reply(ticket_id, body.content)
        await db.commit()
        return {
            "ticket_id": ticket.ticket_id,
            "session_id": ticket.session_id,
            "message_id": message.id,
            "content": message.content,
            "created_at": _iso(message.created_at),
        }


@router.patch(
    "/tickets/{ticket_id}/status", dependencies=[Depends(require_admin)], response_model=dict
)
async def set_handoff_ticket_status(
    ticket_id: str,
    body: TicketStatusInput,
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        ticket = await HandoffService(db).transition(
            ticket_id,
            body.status,
            resolution=body.resolution,
            agent_note=body.agent_note,
            assignee=body.assignee,
        )
        await db.commit()
        return await HandoffService(db).admin_view(ticket)
