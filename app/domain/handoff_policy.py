r"""Shared ticket state machine and handoff rules for user chat and admin console.

Ticket status (7):
    queued -> claimed -> resolved -> closed
       ^          |                    |
       |          +--------------------+--> reopened -> queued
       +-> cancelled (from queued / claimed / reopened)

User chat may only create a ticket, cancel it while it is waiting, and confirm
resolution once the agent has marked it resolved. All claim / reply / resolve /
reopen / assign operations belong to the admin console.
"""

from __future__ import annotations

import re

from app.core.exceptions import InvalidRequestError

TICKET_STATUS_INFO: dict[str, dict[str, str]] = {
    "queued": {
        "label": "排队中",
        "meaning": "工单已进入人工队列，等待坐席接单；用户可撤回。",
    },
    "claimed": {
        "label": "人工处理中",
        "meaning": "坐席已接单并接管会话，Agent 暂停自动回答。",
    },
    "reopened": {
        "label": "已重开待接",
        "meaning": "用户或坐席重新打开已结案工单，回到待接队列。",
    },
    "resolved": {
        "label": "已解决待确认",
        "meaning": "坐席已填写处理结论，等待用户确认后关闭。",
    },
    "closed": {
        "label": "已关闭",
        "meaning": "工单结案，会话恢复 Agent 自动服务。",
    },
    "cancelled": {
        "label": "已取消",
        "meaning": "用户撤回或重复单合并，会话恢复 Agent 自动服务。",
    },
}

TICKET_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"claimed", "cancelled"},
    "claimed": {"resolved", "reopened", "cancelled"},
    "reopened": {"claimed", "cancelled"},
    "resolved": {"closed", "reopened"},
    "closed": {"reopened"},
    "cancelled": set(),
}

ACTIVE_TICKET_STATUSES: frozenset[str] = frozenset({"queued", "claimed", "reopened"})
CANCELLABLE_BY_USER: frozenset[str] = frozenset({"queued", "reopened"})
HANDOFF_STATE_BY_STATUS: dict[str, str] = {
    "queued": "handoff_pending",
    "reopened": "handoff_pending",
    "claimed": "human_takeover",
    "resolved": "awaiting_confirm",
    "closed": "bot",
    "cancelled": "bot",
}

TICKET_CATEGORIES: dict[str, str] = {
    "refund_dispute": "退款争议",
    "return_dispute": "退货争议",
    "complaint": "投诉升级",
    "policy_gap": "政策未覆盖",
    "vip": "VIP 专属",
    "other": "其他咨询",
}

TICKET_QUEUES: dict[str, str] = {
    "aftersale": "售后队列",
    "complaint": "投诉队列",
    "vip": "VIP 队列",
}

TICKET_PRIORITIES: dict[str, str] = {
    "low": "低",
    "normal": "普通",
    "high": "高",
    "urgent": "紧急",
}

_USER_CANCEL_PHRASES = re.compile(r"(撤回|取消转人工|不用人工|不需要人工|转回机器人)")
_COMPLAINT_WORDS = ("投诉", "消协", "监管", "12315", "曝光", "欺诈", "差评", "态度太差")
_URGENT_WORDS = ("消协", "监管", "12315", "曝光", "法院", "律师")
_HIGH_AMOUNT_CENTS = 30000

HANDOFF_RULES: tuple[str, ...] = (
    "人工工单由用户端发起，由管理台坐席端接收与结案；用户端只能发起转人工、查看自己的工单、撤回排队中工单、确认已解决，接单、转派、回复与结案属于坐席端。",
    "同一用户同一会话存在排队中/人工处理中/已重开工单时复用原工单，不重复建单；同 trace 重试幂等。",
    "坐席接单后会话进入人工接管态，Agent 暂停自动回答；人工回复直接写入同一会话消息表。",
    "坐席标记已解决必须填写处理结论，用户确认后工单关闭并恢复 Agent 自动服务。",
    "所有建单、接单、转派、回复、状态流转与用户确认均写入 audit_logs。",
)


def assert_ticket_transition(current: str, target: str) -> None:
    if current == target:
        return
    allowed = TICKET_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise InvalidRequestError(f"工单状态不允许从 {current} 变更为 {target}")


def derive_category(reason: str, trigger: str = "user_request") -> str:
    if any(word in reason for word in _COMPLAINT_WORDS):
        return "complaint"
    if trigger in {"no_evidence", "policy_gap"}:
        return "policy_gap"
    if any(word in reason for word in ("退货", "换货", "寄回")):
        return "return_dispute"
    if any(word in reason for word in ("退款", "退钱", "到账")):
        return "refund_dispute"
    return "other"


def derive_queue(category: str, user_role: str = "customer") -> str:
    if category == "complaint":
        return "complaint"
    if user_role == "vip":
        return "vip"
    return "aftersale"


def derive_priority(
    reason: str,
    *,
    category: str = "other",
    user_role: str = "customer",
    order_total_cents: int = 0,
    failure_count: int = 0,
) -> str:
    if any(word in reason for word in _URGENT_WORDS):
        return "urgent"
    if (
        category == "complaint"
        or user_role == "vip"
        or order_total_cents >= _HIGH_AMOUNT_CENTS
        or failure_count >= 3
    ):
        return "high"
    return "normal"


def is_user_cancel_request(message: str) -> bool:
    return bool(_USER_CANCEL_PHRASES.search(message))


def handoff_guide() -> dict:
    """Full ticket contract rendered by the admin console."""
    return {
        "tickets": TICKET_STATUS_INFO,
        "ticket_transitions": {k: sorted(v) for k, v in TICKET_TRANSITIONS.items()},
        "ticket_categories": TICKET_CATEGORIES,
        "ticket_queues": TICKET_QUEUES,
        "ticket_priorities": TICKET_PRIORITIES,
        "handoff_states": HANDOFF_STATE_BY_STATUS,
        "rules": list(HANDOFF_RULES),
    }
