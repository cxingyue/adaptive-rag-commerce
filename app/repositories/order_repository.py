"""Order, refund and return queries."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.enums import OrderStatus
from app.core.exceptions import DatabaseError, InvalidRequestError
from app.core.ids import new_id
from app.domain.order_policy import assert_order_transition
from app.repositories.models import AuditLogRow, OrderRow, ProductRow, RefundRow, ReturnRow
from app.schemas.order import Order, OrderItem, Product
from app.services.catalog import product_display
from app.services.product_query import extract_product_keywords


def escape_like(term: str) -> str:
    """Escape LIKE wildcards so user input cannot broaden a search."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class OrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_order(self, order_id: str) -> Order | None:
        try:
            result = await self._session.execute(
                select(OrderRow)
                .options(selectinload(OrderRow.items))
                .where(OrderRow.order_id == order_id)
            )
            row = result.scalar_one_or_none()
        except Exception as exc:
            raise DatabaseError("failed to load order") from exc
        if row is None:
            return None
        return _to_order(row)

    async def get_visible_order(self, order_id: str, user_id: str) -> Order:
        """Hide other users' orders as not-found. Demo users may read seed data."""
        order = await self.get_order(order_id)
        if order is None:
            raise InvalidRequestError(f"order not found: {order_id}")
        if order.user_id in {"anonymous", "u_demo"} and user_id in {"anonymous", "u_demo"}:
            return order
        if order.user_id != user_id:
            raise InvalidRequestError(f"order not found: {order_id}")
        return order

    async def list_orders_for_user(self, user_id: str, *, limit: int = 10) -> list[Order]:
        result = await self._session.execute(
            select(OrderRow)
            .options(selectinload(OrderRow.items))
            .where(OrderRow.user_id == user_id)
            .order_by(OrderRow.created_at.desc())
            .limit(limit)
        )
        return [_to_order(row) for row in result.scalars().all()]

    async def update_status(self, order_id: str, status: OrderStatus) -> None:
        order = await self._session.get(OrderRow, order_id)
        if order is None:
            return
        assert_order_transition(order.status, status.value)
        order.status = status.value

    async def create_refund(
        self,
        *,
        order_id: str,
        reason: str,
        trace_id: str,
    ) -> dict:
        """Insert refund + mark order refunding in the same Unit of Work.

        The request session commits in ChatService; this method only flushes.
        If either write fails, the outer rollback drops both.
        """
        order = await self.get_order(order_id)
        if order is None:
            raise InvalidRequestError(f"order not found: {order_id}")
        refund_id = new_id("rf_")[:16]
        try:
            self._session.add(
                RefundRow(
                    refund_id=refund_id,
                    order_id=order.order_id,
                    status="requested",
                    amount_cents=order.total_cents,
                    reason=reason,
                )
            )
            await self.update_status(order.order_id, OrderStatus.REFUNDING)
            await self.write_audit(trace_id, "create_refund", order.order_id)
            await self._session.flush()
        except InvalidRequestError:
            raise
        except Exception as exc:
            raise DatabaseError("failed to create refund") from exc
        return {"refund_id": refund_id, "status": "requested", "order_id": order.order_id}

    async def create_return(
        self,
        *,
        order_id: str,
        reason: str,
        trace_id: str,
    ) -> dict:
        order = await self.get_order(order_id)
        if order is None:
            raise InvalidRequestError(f"order not found: {order_id}")
        return_id = new_id("rt_")[:16]
        try:
            self._session.add(
                ReturnRow(
                    return_id=return_id,
                    order_id=order.order_id,
                    status="requested",
                    reason=reason,
                )
            )
            await self.write_audit(trace_id, "create_return", order.order_id)
            await self._session.flush()
        except Exception as exc:
            raise DatabaseError("failed to create return") from exc
        return {"return_id": return_id, "order_id": order.order_id, "status": "requested"}

    async def cancel_order(self, order_id: str, *, trace_id: str) -> dict:
        order = await self.get_order(order_id)
        if order is None:
            raise InvalidRequestError(f"order not found: {order_id}")
        if order.status not in {OrderStatus.CREATED, OrderStatus.PAID}:
            raise InvalidRequestError("only unpaid or paid-unshipped orders can be cancelled")
        try:
            await self.update_status(order.order_id, OrderStatus.CANCELLED)
            await self.write_audit(trace_id, "cancel_order", order.order_id)
            await self._session.flush()
        except InvalidRequestError:
            raise
        except Exception as exc:
            raise DatabaseError("failed to cancel order") from exc
        return {"order_id": order.order_id, "status": "cancelled"}

    async def write_audit(self, trace_id: str, action: str, order_id: str) -> None:
        self._session.add(AuditLogRow(trace_id=trace_id, action=action, payload=order_id))

    async def get_product(self, sku: str) -> Product | None:
        row = await self._session.get(ProductRow, sku)
        if row is None:
            return None
        return Product(
            sku=row.sku,
            name=row.name,
            category=row.category,
            price_cents=row.price_cents,
            inventory=row.inventory,
            tags=[tag for tag in row.tags.split(",") if tag],
            description=row.description,
            **product_display(row.sku),
        )

    async def search_products(self, query: str, *, limit: int = 5) -> list[Product]:
        """Rank catalog items by keyword coverage, synonyms and field weights."""
        rows = (await self._session.execute(select(ProductRow))).scalars().all()
        rows = [row for row in rows if (row.status or "on_shelf") == "on_shelf"]
        keywords = extract_product_keywords(query)
        if not keywords:
            return []
        terms = [query.strip()] + keywords
        # Core terms are the leading (highest-weight) synonyms for the subject;
        # restricting the pool to items matching one of them prevents broad
        # descriptors like "防水 / 运动 / 300" from pulling unrelated SKUs.
        core = [k.lower() for k in keywords[:3]]
        pool = [
            row
            for row in rows
            if any(
                c in ((row.name or "") + (row.tags or "") + (row.category or "")).lower()
                for c in core
            )
        ]
        scored: list[tuple[int, int, ProductRow]] = []
        for index, row in enumerate(pool or rows):
            name = (row.name or "").lower()
            category = (row.category or "").lower()
            tags = (row.tags or "").lower()
            description = (row.description or "").lower()
            score = 0
            exact = query.strip().lower()
            if exact and exact in name:
                score += 10
            elif exact and (exact in tags or exact in category):
                score += 5
            for pos, term in enumerate(terms):
                t = term.lower()
                if not t:
                    continue
                weight = 2 if pos == 0 else (1 if pos <= len(keywords) else 0.6)
                if t in name:
                    score += round(6 * weight)
                if t in tags:
                    score += round(4 * weight)
                if t in category:
                    score += round(3 * weight)
                if t in description:
                    score += round(2 * weight)
            if score > 0:
                scored.append((score, -index, row))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [_to_product(row) for _, _, row in scored[:limit]]

    async def get_refunds(self, order_id: str) -> list[RefundRow]:
        result = await self._session.execute(
            select(RefundRow).where(RefundRow.order_id == order_id)
        )
        return list(result.scalars().all())


def _to_product(row: ProductRow) -> Product:
    return Product(
        sku=row.sku,
        name=row.name,
        category=row.category,
        price_cents=row.price_cents,
        inventory=row.inventory,
        tags=[tag for tag in row.tags.split(",") if tag],
        description=row.description,
        **product_display(row.sku),
    )


def _to_order(row: OrderRow) -> Order:
    return Order(
        order_id=row.order_id,
        user_id=row.user_id,
        status=OrderStatus(row.status),
        items=[
            OrderItem(
                sku=item.sku,
                name=item.name,
                quantity=item.quantity,
                unit_price_cents=item.unit_price_cents,
                customized=item.customized,
            )
            for item in row.items
        ],
        total_cents=row.total_cents,
        created_at=row.created_at,
        paid_at=row.paid_at,
        shipped_at=row.shipped_at,
        delivered_at=row.delivered_at,
        tracking_no=row.tracking_no,
        receiver_city=row.receiver_city,
    )
