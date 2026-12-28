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
        trace_id: str,
        reason: str,
        trigger: str = "user_request",
        priority: str = "normal",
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
            status="queued",
            created_at=now,
            updated_at=now,
        )
        self._session.add(ticket)
        await self._session.flush()
        return self._to_model(ticket)

    async def get(self, ticket_id: str) -> HandoffTicket | None:
        row = await self._session.get(HandoffTicketRow, ticket_id)
        return self._to_model(row) if row else None

    async def list(self, *, status: str | None = None, limit: int = 50) -> list[HandoffTicket]:
        stmt = select(HandoffTicketRow).order_by(HandoffTicketRow.created_at.desc()).limit(limit)
        if status:
            stmt = stmt.where(HandoffTicketRow.status == status)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_model(row) for row in rows]

    async def update(
        self,
        ticket_id: str,
        *,
        status: str | None = None,
        agent_note: str | None = None,
    ) -> HandoffTicket | None:
        row = await self._session.get(HandoffTicketRow, ticket_id)
        if row is None:
            return None
        if status is not None:
            if status not in {"queued", "claimed", "closed"}:
                raise InvalidRequestError("invalid ticket status")
            row.status = status
        if agent_note is not None:
            row.agent_note = agent_note[:1000]
        row.updated_at = utcnow()
        await self._session.flush()
        return self._to_model(row)

    def _to_model(self, row: HandoffTicketRow) -> HandoffTicket:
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
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
