"""Shared business state machines for the admin console and the Agent tools."""

from __future__ import annotations

from app.core.exceptions import InvalidRequestError

ORDER_TRANSITIONS: dict[str, set[str]] = {
    "created": {"paid", "cancelled"},
    "paid": {"shipped", "cancelled", "refunding"},
    "shipped": {"delivered", "refunding"},
    "delivered": {"refunding", "completed"},
    "refunding": {"refunded", "delivered", "shipped", "completed"},
    "refunded": set(),
    "cancelled": set(),
    "completed": set(),
}

REFUND_STAGES: tuple[str, ...] = ("requested", "reviewing", "approved", "paid_out", "rejected")

REFUND_TRANSITIONS: dict[str, set[str]] = {
    "requested": {"reviewing", "rejected"},
    "reviewing": {"approved", "rejected"},
    "approved": {"paid_out", "rejected"},
    "paid_out": set(),
    "rejected": set(),
}

RETURN_TRANSITIONS: dict[str, set[str]] = {
    "requested": {"reviewing", "rejected"},
    "reviewing": {"approved", "rejected"},
    "approved": {"shipped", "rejected"},
    "shipped": {"received"},
    "received": {"completed"},
    "completed": set(),
    "rejected": set(),
}

PRODUCT_STATUSES: frozenset[str] = frozenset({"on_shelf", "off_shelf"})
WRITE_RISKS: frozenset[str] = frozenset(
    {"cancel_order", "create_refund_request", "create_return_request"}
)


def assert_order_transition(current: str, target: str) -> None:
    if current == target:
        return
    allowed = ORDER_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise InvalidRequestError(f"订单状态不允许从 {current} 变更为 {target}")


def assert_refund_transition(current: str, target: str) -> None:
    if current == target:
        return
    allowed = REFUND_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise InvalidRequestError(f"退款单状态不允许从 {current} 变更为 {target}")


def assert_return_transition(current: str, target: str) -> None:
    if current == target:
        return
    allowed = RETURN_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise InvalidRequestError(f"退货单状态不允许从 {current} 变更为 {target}")


def order_status_for_refund_stage(stage: str, *, restore: str = "delivered") -> str:
    if stage in {"paid_out", "refunded"}:
        return "refunded"
    if stage == "rejected":
        return restore
    return "refunding"
