r"""Shared business state machines and after-sale rules for Agent and admin console.

Order status (8):
    created -> paid -> shipped -> delivered -> completed
       |         |         |           |
       +-> cancelled      +----+-------+-> refunding -> refunded / delivered

Refund ticket (5, money only, no physical return):
    requested -> reviewing -> approved -> paid_out
          \          \          \
           +----------+----------+-> rejected

Return ticket (7, ship item back, then refund after inspection):
    requested -> reviewing -> approved -> shipped -> received -> completed
          \          \          \                                /
           +----------+----------+-----> rejected <-------------+

Every transition and every after-sale linkage is enforced in one place so the
chat Agent and the admin console never disagree about what is legal.
"""

from __future__ import annotations

from app.core.exceptions import InvalidRequestError
from app.domain.handoff_policy import HANDOFF_RULES, handoff_guide

ORDER_STATUS_INFO: dict[str, dict[str, str]] = {
    "created": {
        "label": "待支付",
        "meaning": "订单已创建，尚未付款；可支付或取消。",
    },
    "paid": {
        "label": "已支付待发货",
        "meaning": "已付款、仓库未出库；可发货，或取消并原路退回。",
    },
    "shipped": {
        "label": "已发货",
        "meaning": "已出库并有物流运单；不能再取消，只能走退款或退货售后。",
    },
    "delivered": {
        "label": "已签收",
        "meaning": "已妥投；可申请售后（定制件不适用七天无理由），也可正常完成。",
    },
    "refunding": {
        "label": "售后处理中",
        "meaning": "存在审核或处理中的退款单/退货单；结案后出款或恢复。",
    },
    "refunded": {
        "label": "已退款",
        "meaning": "退款单已出款，货款已退回，订单终态。",
    },
    "cancelled": {
        "label": "已取消",
        "meaning": "发货前撤销，未产生物流，订单终态。",
    },
    "completed": {
        "label": "已完成",
        "meaning": "已过售后期并正常结案，订单终态。",
    },
}

ORDER_TRANSITIONS: dict[str, set[str]] = {
    "created": {"paid", "cancelled"},
    "paid": {"shipped", "cancelled", "refunding"},
    "shipped": {"delivered", "refunding"},
    "delivered": {"completed", "refunding"},
    "refunding": {"refunded", "delivered", "shipped", "completed"},
    "refunded": set(),
    "cancelled": set(),
    "completed": set(),
}

REFUND_STATUS_INFO: dict[str, dict[str, str]] = {
    "requested": {
        "label": "待审核",
        "meaning": "仅申请退钱、不寄回商品；等待客服或管理台审核。",
    },
    "reviewing": {
        "label": "审核中",
        "meaning": "核实订单状态、金额与原因，决定同意或驳回。",
    },
    "approved": {
        "label": "审核通过待出款",
        "meaning": "已同意退款，等待财务按原渠道打款，尚未到账。",
    },
    "paid_out": {
        "label": "已退回",
        "meaning": "打款完成，联动订单变为「已退款」。",
    },
    "rejected": {
        "label": "已驳回",
        "meaning": "审核不通过，若无其他在途售后则订单恢复签收状态。",
    },
}

REFUND_STAGES: tuple[str, ...] = ("requested", "reviewing", "approved", "paid_out", "rejected")

REFUND_TRANSITIONS: dict[str, set[str]] = {
    "requested": {"reviewing", "rejected"},
    "reviewing": {"approved", "rejected"},
    "approved": {"paid_out", "rejected"},
    "paid_out": set(),
    "rejected": set(),
}

RETURN_STATUS_INFO: dict[str, dict[str, str]] = {
    "requested": {
        "label": "待审核",
        "meaning": "申请把商品寄回（换货或退货退款）；等待审核。",
    },
    "reviewing": {
        "label": "审核中",
        "meaning": "核实是否符合退货条件（定制件、吊牌、时效等）。",
    },
    "approved": {
        "label": "待寄回",
        "meaning": "审核通过，向用户给出退货地址与寄回指引。",
    },
    "shipped": {
        "label": "寄回在途",
        "meaning": "用户已寄回，记录寄回运单号并等待仓库签收。",
    },
    "received": {
        "label": "已收货验收",
        "meaning": "仓库签收并验货，合格后推进关联退款单出款。",
    },
    "completed": {
        "label": "售后完成",
        "meaning": "验收合格且退款已出款，联动订单变为「已退款」。",
    },
    "rejected": {
        "label": "已驳回",
        "meaning": "不符合退货条件，用户无需寄回。",
    },
}

RETURN_TRANSITIONS: dict[str, set[str]] = {
    "requested": {"reviewing", "rejected"},
    "reviewing": {"approved", "rejected"},
    "approved": {"shipped", "rejected"},
    "shipped": {"received", "rejected"},
    "received": {"completed", "rejected"},
    "completed": set(),
    "rejected": set(),
}

PRODUCT_STATUSES: frozenset[str] = frozenset({"on_shelf", "off_shelf"})
PRODUCT_STATUS_LABELS: dict[str, str] = {"on_shelf": "在售", "off_shelf": "已下架"}
WRITE_RISKS: frozenset[str] = frozenset(
    {"cancel_order", "create_refund_request", "create_return_request"}
)

BUSINESS_RULES: tuple[str, ...] = (
    "订单只有 created / paid 可取消；shipped / delivered 之后只能走退款或退货售后。",
    "退款单只退钱不寄回，适用于未发货退款、仅退款不退货等场景；出款后订单变为 refunded。",
    "退货单要先把商品寄回，仓库验收合格后才触发关联退款单出款；两者通过 refund_id 关联。",
    "定制商品不支持七天无理由退货，但质量问题可走质量售后通道。",
    "退款单或退货单被驳回时，若订单处于 refunding 且无其他在途售后单，恢复为 delivered。",
    "管理端与客服 Agent 共用同一套状态机、数据库和审计日志，任何变更立即在对话中生效。",
)

REFUND_ALLOWED_ORDER_STATUSES: frozenset[str] = frozenset(
    {"paid", "shipped", "delivered", "refunding"}
)
RETURN_ALLOWED_ORDER_STATUSES: frozenset[str] = frozenset({"shipped", "delivered", "refunding"})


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


def assert_can_create_refund(order_status: str) -> None:
    if order_status not in REFUND_ALLOWED_ORDER_STATUSES:
        raise InvalidRequestError(f"订单状态 {order_status} 不允许发起仅退款")


def assert_can_create_return(order_status: str) -> None:
    if order_status not in RETURN_ALLOWED_ORDER_STATUSES:
        raise InvalidRequestError(f"订单状态 {order_status} 不允许发起退货寄回")


def order_status_for_refund_stage(stage: str, *, restore: str = "delivered") -> str:
    if stage in {"paid_out", "refunded"}:
        return "refunded"
    if stage == "rejected":
        return restore
    return "refunding"


def status_guide() -> dict:
    """Full state and after-sale contract rendered by the admin console."""
    return {
        "orders": ORDER_STATUS_INFO,
        "order_transitions": {k: sorted(v) for k, v in ORDER_TRANSITIONS.items()},
        "refunds": REFUND_STATUS_INFO,
        "refund_transitions": {k: sorted(v) for k, v in REFUND_TRANSITIONS.items()},
        "returns": RETURN_STATUS_INFO,
        "return_transitions": {k: sorted(v) for k, v in RETURN_TRANSITIONS.items()},
        "product_statuses": PRODUCT_STATUS_LABELS,
        **handoff_guide(),
        "rules": list(BUSINESS_RULES) + list(HANDOFF_RULES),
    }
