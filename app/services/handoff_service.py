"""Handoff domain service shared by chat Agent, user API and admin console."""

from __future__ import annotations

import json
import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidRequestError
from app.core.ids import new_trace_id
from app.core.time import utcnow
from app.domain.handoff_policy import (
    CANCELLABLE_BY_USER,
    HANDOFF_STATE_BY_STATUS,
    TICKET_CATEGORIES,
    TICKET_PRIORITIES,
    TICKET_QUEUES,
    TICKET_STATUS_INFO,
    assert_ticket_transition,
    derive_category,
    derive_priority,
    derive_queue,
)
from app.repositories.handoff_repository import HandoffTicket, HandoffTicketRepository
from app.repositories.models import (
    ActionProposalRow,
    AuditLogRow,
    MessageRow,
    OrderRow,
    SessionRow,
    UserRow,
)

_ENTITY_RE = re.compile(r"ORD\d{4,}|RF\d{3,}|RT\d{3,}|SKU[-_][A-Za-z0-9_-]+", re.IGNORECASE)
_PRIORITY_RANK = {"urgent": 0, "high": 1, "normal": 2, "low": 3}


class HandoffService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = HandoffTicketRepository(session)

    def _audit(self, action: str, payload: dict) -> None:
        self._session.add(
            AuditLogRow(
                trace_id=new_trace_id(),
                action=action,
                payload=json.dumps(payload, ensure_ascii=False),
                created_at=utcnow(),
            )
        )

    async def _sync_session(self, ticket: HandoffTicket) -> None:
        row = await self._session.get(SessionRow, ticket.session_id)
        if row is None:
            row = SessionRow(
                session_id=ticket.session_id,
                user_id=ticket.user_id,
                created_at=utcnow(),
            )
            self._session.add(row)
        row.handoff_ticket_id = ticket.ticket_id
        row.handoff_state = HANDOFF_STATE_BY_STATUS.get(ticket.status, "bot")
        row.updated_at = utcnow()
        await self._session.flush()

    async def _build_context(
        self,
        *,
        user_id: str,
        session_id: str,
        reason: str,
        related_order_id: str = "",
        source_action_id: str = "",
        intent: str = "",
        strategy: str = "",
        extra: dict | None = None,
    ) -> dict:
        messages = (
            (
                await self._session.execute(
                    select(MessageRow)
                    .where(MessageRow.session_id == session_id)
                    .order_by(MessageRow.id.desc())
                    .limit(8)
                )
            )
            .scalars()
            .all()
        )
        recent = [{"role": m.role, "content": m.content[:220]} for m in reversed(messages)]
        pending = (
            (
                await self._session.execute(
                    select(ActionProposalRow).where(
                        ActionProposalRow.user_id == user_id,
                        ActionProposalRow.session_id == session_id,
                        ActionProposalRow.status == "pending",
                    )
                )
            )
            .scalars()
            .first()
        )
        entities = sorted(set(_ENTITY_RE.findall(reason + " " + related_order_id)))
        if related_order_id:
            entities.append(related_order_id)
        context = {
            "summary": reason[:300],
            "entities": sorted(set(entities)),
            "related_order_id": related_order_id,
            "source_action_id": source_action_id or (pending.action_id if pending else ""),
            "pending_tool": pending.tool_name if pending else "",
            "pending_arguments": json.loads(pending.arguments_json or "{}") if pending else {},
            "intent": intent,
            "strategy": strategy,
            "recent_messages": recent,
        }
        if extra:
            context.update(extra)
        return context

    async def request_handoff(
        self,
        *,
        user_id: str,
        session_id: str,
        reason: str,
        trace_id: str = "",
        trigger: str = "user_request",
        priority: str | None = None,
        category: str | None = None,
        related_order_id: str = "",
        source_action_id: str = "",
        intent: str = "",
        strategy: str = "",
        extra: dict | None = None,
    ) -> tuple[HandoffTicket, bool]:
        """Create a handoff ticket, or reuse the active one in the same session."""
        reason = (reason or "用户要求人工客服").strip()[:200]
        active = await self._repo.find_active(user_id=user_id, session_id=session_id)
        if active is not None:
            return active, True
        by_trace = await self._repo.find_by_trace(
            user_id=user_id, session_id=session_id, trace_id=trace_id
        )
        if by_trace is not None:
            return by_trace, True

        user = await self._session.get(UserRow, user_id)
        user_role = user.role if user else "customer"
        order_total = 0
        if related_order_id:
            order = await self._session.get(OrderRow, related_order_id)
            if order is not None:
                order_total = order.total_cents
        resolved_category = category or derive_category(reason, trigger)
        resolved_priority = priority or derive_priority(
            reason,
            category=resolved_category,
            user_role=user_role,
            order_total_cents=order_total,
        )
        if resolved_priority not in TICKET_PRIORITIES:
            resolved_priority = "normal"
        resolved_queue = derive_queue(resolved_category, user_role)
        context = await self._build_context(
            user_id=user_id,
            session_id=session_id,
            reason=reason,
            related_order_id=related_order_id,
            source_action_id=source_action_id,
            intent=intent,
            strategy=strategy,
            extra=extra,
        )
        now = utcnow()
        sla_hours = 2 if resolved_priority in {"high", "urgent"} else 8
        ticket = await self._repo.create(
            user_id=user_id,
            session_id=session_id,
            trace_id=trace_id,
            reason=reason,
            trigger=trigger,
            priority=resolved_priority,
            category=resolved_category,
            queue=resolved_queue,
            related_order_id=related_order_id or context.get("related_order_id", ""),
            source_action_id=context.get("source_action_id", ""),
            context_json=context,
            sla_due_at=now + timedelta(hours=sla_hours),
        )
        await self._sync_session(ticket)
        self._audit(
            "ticket_created",
            {
                "ticket_id": ticket.ticket_id,
                "user_id": user_id,
                "session_id": session_id,
                "trigger": trigger,
                "category": ticket.category,
                "priority": ticket.priority,
                "queue": ticket.queue,
            },
        )
        await self._session.flush()
        return ticket, False

    async def claim(self, ticket_id: str, assignee: str) -> HandoffTicket:
        ticket = await self._repo.get(ticket_id)
        if ticket is None:
            raise InvalidRequestError("工单不存在")
        assert_ticket_transition(ticket.status, "claimed")
        updated = await self._repo.update(ticket_id, status="claimed", assignee=assignee or "坐席")
        assert updated is not None
        await self._sync_session(updated)
        self._audit("ticket_claimed", {"ticket_id": ticket_id, "assignee": updated.assignee})
        await self._session.flush()
        return updated

    async def assign(self, ticket_id: str, assignee: str) -> HandoffTicket:
        ticket = await self._repo.get(ticket_id)
        if ticket is None:
            raise InvalidRequestError("工单不存在")
        if ticket.status not in {"queued", "claimed", "reopened"}:
            raise InvalidRequestError("当前工单状态不可转派")
        updated = await self._repo.update(ticket_id, assignee=assignee)
        assert updated is not None
        self._audit("ticket_assigned", {"ticket_id": ticket_id, "assignee": assignee})
        await self._session.flush()
        return updated

    async def reply(
        self, ticket_id: str, content: str, assignee: str = ""
    ) -> tuple[HandoffTicket, MessageRow]:
        ticket = await self._repo.get(ticket_id)
        if ticket is None:
            raise InvalidRequestError("工单不存在")
        if ticket.status != "claimed":
            raise InvalidRequestError("请先接单再回复用户")
        content = (content or "").strip()
        if not content:
            raise InvalidRequestError("回复内容不能为空")
        author = assignee or ticket.assignee or "人工客服"
        message = MessageRow(
            session_id=ticket.session_id,
            role="assistant",
            content=content[:2000],
            meta_json=json.dumps(
                {"source": "human", "ticket_id": ticket_id, "assignee": author},
                ensure_ascii=False,
            ),
            created_at=utcnow(),
        )
        self._session.add(message)
        await self._session.flush()
        self._audit(
            "ticket_reply",
            {"ticket_id": ticket_id, "assignee": author, "length": len(content)},
        )
        await self._session.flush()
        return ticket, message

    async def transition(
        self,
        ticket_id: str,
        target: str,
        *,
        resolution: str | None = None,
        agent_note: str | None = None,
        assignee: str | None = None,
        actor: str = "admin",
    ) -> HandoffTicket:
        ticket = await self._repo.get(ticket_id)
        if ticket is None:
            raise InvalidRequestError("工单不存在")
        assert_ticket_transition(ticket.status, target)
        if target == "resolved" and not (resolution or ticket.resolution).strip():
            raise InvalidRequestError("标记已解决前必须填写处理结论")
        updated = await self._repo.update(
            ticket_id,
            status=target,
            resolution=resolution,
            agent_note=agent_note,
            assignee=assignee,
            closed_at=utcnow() if target == "closed" else None,
        )
        assert updated is not None
        await self._sync_session(updated)
        self._audit(
            "ticket_status",
            {"ticket_id": ticket_id, "from": ticket.status, "to": target, "actor": actor},
        )
        await self._session.flush()
        return updated

    async def user_cancel(self, ticket_id: str, user_id: str) -> HandoffTicket:
        ticket = await self._repo.get(ticket_id)
        if ticket is None:
            raise InvalidRequestError("工单不存在")
        if ticket.user_id != user_id:
            raise InvalidRequestError("工单不存在或无权操作")
        if ticket.status not in CANCELLABLE_BY_USER:
            raise InvalidRequestError("当前工单状态不可由用户撤回")
        updated = await self._repo.update(ticket_id, status="cancelled")
        assert updated is not None
        await self._sync_session(updated)
        self._audit("ticket_cancelled", {"ticket_id": ticket_id, "user_id": user_id})
        await self._session.flush()
        return updated

    async def user_confirm_resolve(self, ticket_id: str, user_id: str) -> HandoffTicket:
        ticket = await self._repo.get(ticket_id)
        if ticket is None:
            raise InvalidRequestError("工单不存在")
        if ticket.user_id != user_id:
            raise InvalidRequestError("工单不存在或无权操作")
        if ticket.status != "resolved":
            raise InvalidRequestError("只有已解决待确认的工单可以由用户确认关闭")
        assert_ticket_transition(ticket.status, "closed")
        updated = await self._repo.update(
            ticket_id, status="closed", customer_confirmed=True, closed_at=utcnow()
        )
        assert updated is not None
        await self._sync_session(updated)
        self._audit("ticket_confirmed", {"ticket_id": ticket_id, "user_id": user_id})
        await self._session.flush()
        return updated

    async def user_reopen(self, ticket_id: str, user_id: str) -> HandoffTicket:
        ticket = await self._repo.get(ticket_id)
        if ticket is None:
            raise InvalidRequestError("工单不存在")
        if ticket.user_id != user_id:
            raise InvalidRequestError("工单不存在或无权操作")
        if ticket.status != "resolved":
            raise InvalidRequestError("只有已解决待确认的工单可以由用户重新打开")
        assert_ticket_transition(ticket.status, "reopened")
        updated = await self._repo.update(ticket_id, status="reopened", customer_confirmed=False)
        assert updated is not None
        await self._sync_session(updated)
        self._audit("ticket_reopened", {"ticket_id": ticket_id, "user_id": user_id})
        await self._session.flush()
        return updated

    async def queue_position(self, ticket: HandoffTicket) -> int:
        if ticket.status not in {"queued", "reopened"}:
            return 0
        waiting = await self._repo.list(statuses=["queued", "reopened"], limit=500)
        rank = _PRIORITY_RANK.get(ticket.priority, 2)
        ahead = 0
        for other in waiting:
            if other.ticket_id == ticket.ticket_id or other.queue != ticket.queue:
                continue
            other_rank = _PRIORITY_RANK.get(other.priority, 2)
            other_created = other.created_at.replace(tzinfo=None)
            this_created = ticket.created_at.replace(tzinfo=None)
            if other_rank < rank or (other_rank == rank and other_created < this_created):
                ahead += 1
        return ahead + 1

    async def public_view(self, ticket: HandoffTicket) -> dict:
        """User-facing ticket view: no internal agent notes or cross-user data."""
        return {
            "ticket_id": ticket.ticket_id,
            "user_id": ticket.user_id,
            "session_id": ticket.session_id,
            "status": ticket.status,
            "status_label": TICKET_STATUS_INFO.get(ticket.status, {}).get("label", ticket.status),
            "reason": ticket.reason,
            "category": ticket.category,
            "category_label": TICKET_CATEGORIES.get(ticket.category, ticket.category),
            "queue": ticket.queue,
            "queue_label": TICKET_QUEUES.get(ticket.queue, ticket.queue),
            "priority": ticket.priority,
            "priority_label": TICKET_PRIORITIES.get(ticket.priority, ticket.priority),
            "assignee": ticket.assignee,
            "resolution": ticket.resolution,
            "customer_confirmed": ticket.customer_confirmed,
            "position": await self.queue_position(ticket),
            "sla_due_at": ticket.sla_due_at.isoformat() if ticket.sla_due_at else "",
            "related_order_id": ticket.related_order_id,
            "summary": ticket.context_json.get("summary", ""),
            "created_at": ticket.created_at.isoformat(),
            "updated_at": ticket.updated_at.isoformat(),
        }

    async def admin_view(self, ticket: HandoffTicket) -> dict:
        return {
            **ticket.model_dump(exclude={"preview"}),
            "status_label": TICKET_STATUS_INFO.get(ticket.status, {}).get("label", ticket.status),
            "category_label": TICKET_CATEGORIES.get(ticket.category, ticket.category),
            "queue_label": TICKET_QUEUES.get(ticket.queue, ticket.queue),
            "priority_label": TICKET_PRIORITIES.get(ticket.priority, ticket.priority),
            "position": await self.queue_position(ticket),
            "created_at": ticket.created_at.isoformat(),
            "updated_at": ticket.updated_at.isoformat(),
            "sla_due_at": ticket.sla_due_at.isoformat() if ticket.sla_due_at else "",
            "closed_at": ticket.closed_at.isoformat() if ticket.closed_at else "",
        }
