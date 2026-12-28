"""Persistence for human-confirmed actions and human handoff tickets."""

from __future__ import annotations

import json
from datetime import datetime

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import InvalidRequestError
from app.core.ids import new_id
from app.core.time import utcnow
from app.domain.handoff_policy import ACTIVE_TICKET_STATUSES, assert_ticket_transition
from app.repositories.models import ActionProposalRow, HandoffTicketRow
from app.schemas.chat import ActionProposal


class HandoffTicket(BaseModel):
    ticket_id: str
    user_id: str
    session_id: str
    trace_id: str = ""
    reason: str
    trigger: str = "user_request"
    priority: str = "normal"
    status: str = "queued"
    agent_note: str = ""
    category: str = "other"
    queue: str = "aftersale"
    assignee: str = ""
    resolution: str = ""
    context_json: dict = Field(default_factory=dict)
    related_order_id: str = ""
    source_action_id: str = ""
    customer_confirmed: bool = False
    sla_due_at: datetime | None = None
    closed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    preview: list[str] = Field(default_factory=list)


class ActionProposalRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, proposal: ActionProposal) -> None:
        self._session.add(
            ActionProposalRow(
                action_id=proposal.action_id,
                user_id=proposal.user_id,
                session_id=proposal.session_id,
                tool_name=proposal.tool_name,
                arguments_json=json.dumps(proposal.arguments, ensure_ascii=False, sort_keys=True),
                risk=proposal.risk.value,
                status="pending",
            )
        )
        await self._session.flush()

    async def get(self, action_id: str) -> ActionProposalRow | None:
        return await self._session.get(ActionProposalRow, action_id)

    async def verify(
        self,
        action_id: str,
        *,
        user_id: str,
        session_id: str,
        tool_name: str,
        arguments: dict,
    ) -> ActionProposalRow:
        row = await self._session.get(ActionProposalRow, action_id)
        if row is None:
            raise InvalidRequestError("未找到该确认动作，请重新发起请求")
        if row.user_id != user_id or row.session_id != session_id:
            raise InvalidRequestError("确认动作与当前用户或会话不匹配")
        if row.status != "pending":
            raise InvalidRequestError("该确认动作已被使用或失效")
        expected = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
        if row.tool_name != tool_name or row.arguments_json != expected:
            raise InvalidRequestError("确认动作的参数与当前操作不一致")
        return row

    async def mark_used(self, row: ActionProposalRow) -> None:
        row.status = "used"
        await self._session.flush()

    async def decline_pending(self, *, user_id: str, session_id: str) -> int:
        """Invalidate all outstanding proposals in a session after user declines."""
        rows = (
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
            .all()
        )
        for row in rows:
            row.status = "rejected"
        if rows:
            await self._session.flush()
        return len(rows)


class HandoffTicketRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        user_id: str,
        session_id: str,
        trace_id: str = "",
        reason: str,
        trigger: str = "user_request",
        priority: str = "normal",
        status: str = "queued",
        category: str = "other",
        queue: str = "aftersale",
        assignee: str = "",
        resolution: str = "",
        context_json: dict | None = None,
        related_order_id: str = "",
        source_action_id: str = "",
        customer_confirmed: bool = False,
        sla_due_at: datetime | None = None,
        closed_at: datetime | None = None,
    ) -> HandoffTicket:
        now = utcnow()
        ticket = HandoffTicketRow(
            ticket_id=new_id("tk_")[:16],
            user_id=user_id,
            session_id=session_id,
            trace_id=trace_id,
            reason=reason,
            trigger=trigger,
            priority=priority,
            status=status,
            category=category,
            queue=queue,
            assignee=assignee,
            resolution=resolution,
            context_json=json.dumps(context_json or {}, ensure_ascii=False),
            related_order_id=related_order_id,
            source_action_id=source_action_id,
            customer_confirmed=customer_confirmed,
            sla_due_at=sla_due_at,
            closed_at=closed_at,
            created_at=now,
            updated_at=now,
        )
        self._session.add(ticket)
        await self._session.flush()
        return self._to_model(ticket)

    async def get(self, ticket_id: str) -> HandoffTicket | None:
        row = await self._session.get(HandoffTicketRow, ticket_id)
        return self._to_model(row) if row else None

    async def find_active(self, *, user_id: str, session_id: str) -> HandoffTicket | None:
        stmt = (
            select(HandoffTicketRow)
            .where(
                HandoffTicketRow.user_id == user_id,
                HandoffTicketRow.session_id == session_id,
                HandoffTicketRow.status.in_(sorted(ACTIVE_TICKET_STATUSES)),
            )
            .order_by(HandoffTicketRow.created_at.desc())
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalars().first()
        return self._to_model(row) if row else None

    async def find_by_trace(
        self, *, user_id: str, session_id: str, trace_id: str
    ) -> HandoffTicket | None:
        if not trace_id:
            return None
        stmt = (
            select(HandoffTicketRow)
            .where(
                HandoffTicketRow.user_id == user_id,
                HandoffTicketRow.session_id == session_id,
                HandoffTicketRow.trace_id == trace_id,
            )
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalars().first()
        return self._to_model(row) if row else None

    async def list(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
        user_id: str | None = None,
        queue: str | None = None,
        priority: str | None = None,
        assignee: str | None = None,
        statuses: list[str] | None = None,
    ) -> list[HandoffTicket]:
        stmt = select(HandoffTicketRow).order_by(HandoffTicketRow.created_at.desc())
        if status:
            stmt = stmt.where(HandoffTicketRow.status == status)
        if statuses:
            stmt = stmt.where(HandoffTicketRow.status.in_(statuses))
        if user_id:
            stmt = stmt.where(HandoffTicketRow.user_id == user_id)
        if queue:
            stmt = stmt.where(HandoffTicketRow.queue == queue)
        if priority:
            stmt = stmt.where(HandoffTicketRow.priority == priority)
        if assignee:
            stmt = stmt.where(HandoffTicketRow.assignee == assignee)
        rows = (await self._session.execute(stmt.limit(limit))).scalars().all()
        return [self._to_model(row) for row in rows]

    async def count_waiting(self, *, queue: str | None = None) -> int:
        stmt = select(HandoffTicketRow).where(HandoffTicketRow.status.in_(["queued", "reopened"]))
        if queue:
            stmt = stmt.where(HandoffTicketRow.queue == queue)
        rows = (await self._session.execute(stmt)).scalars().all()
        return len(rows)

    async def update(
        self,
        ticket_id: str,
        *,
        status: str | None = None,
        agent_note: str | None = None,
        assignee: str | None = None,
        resolution: str | None = None,
        customer_confirmed: bool | None = None,
        closed_at: datetime | None = None,
        check_transition: bool = True,
    ) -> HandoffTicket | None:
        row = await self._session.get(HandoffTicketRow, ticket_id)
        if row is None:
            return None
        if status is not None:
            if status not in {
                "queued",
                "claimed",
                "reopened",
                "resolved",
                "closed",
                "cancelled",
            }:
                raise InvalidRequestError("invalid ticket status")
            if check_transition:
                assert_ticket_transition(row.status, status)
            row.status = status
        if agent_note is not None:
            row.agent_note = agent_note[:1000]
        if assignee is not None:
            row.assignee = assignee[:64]
        if resolution is not None:
            row.resolution = resolution[:1000]
        if customer_confirmed is not None:
            row.customer_confirmed = customer_confirmed
        if closed_at is not None:
            row.closed_at = closed_at
        row.updated_at = utcnow()
        await self._session.flush()
        return self._to_model(row)

    def to_model(self, row: HandoffTicketRow) -> HandoffTicket:
        return self._to_model(row)

    def _to_model(self, row: HandoffTicketRow) -> HandoffTicket:
        try:
            context = json.loads(row.context_json or "{}")
            if not isinstance(context, dict):
                context = {}
        except (ValueError, TypeError):
            context = {}
        return HandoffTicket(
            ticket_id=row.ticket_id,
            user_id=row.user_id,
            session_id=row.session_id,
            trace_id=row.trace_id or "",
            reason=row.reason,
            trigger=row.trigger,
            priority=row.priority,
            status=row.status,
            agent_note=row.agent_note or "",
            category=row.category or "other",
            queue=row.queue or "aftersale",
            assignee=row.assignee or "",
            resolution=row.resolution or "",
            context_json=context,
            related_order_id=row.related_order_id or "",
            source_action_id=row.source_action_id or "",
            customer_confirmed=bool(row.customer_confirmed),
            sla_due_at=row.sla_due_at,
            closed_at=row.closed_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
