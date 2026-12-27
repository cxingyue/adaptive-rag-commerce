"""Human handoff ticket queue API."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.dependencies import get_container
from app.repositories.handoff_repository import HandoffTicket, HandoffTicketRepository
from app.repositories.session_repository import SessionRepository
from app.services.container import AppContainer

router = APIRouter(prefix="/tickets", tags=["tickets"])


class TicketUpdate(BaseModel):
    status: str | None = Field(default=None, pattern="^(queued|claimed|closed)$")
    agent_note: str | None = Field(default=None, max_length=1000)


@router.get("", response_model=list[HandoffTicket])
async def list_tickets(
    status: str | None = None,
    limit: int = 50,
    container: AppContainer = Depends(get_container),
) -> list[HandoffTicket]:
    async with container.session_factory() as db:
        return await HandoffTicketRepository(db).list(status=status, limit=limit)


@router.get("/{ticket_id}", response_model=HandoffTicket)
async def get_ticket(
    ticket_id: str,
    container: AppContainer = Depends(get_container),
) -> HandoffTicket:
    async with container.session_factory() as db:
        ticket = await HandoffTicketRepository(db).get(ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail="ticket not found")
        messages = await SessionRepository(db).recent_messages(ticket.session_id, limit=8)
        ticket.preview = [f"{m.role}: {m.content[:220]}" for m in messages]
        return ticket


@router.patch("/{ticket_id}", response_model=HandoffTicket)
async def update_ticket(
    ticket_id: str,
    payload: TicketUpdate,
    container: AppContainer = Depends(get_container),
) -> HandoffTicket:
    async with container.session_factory() as db:
        ticket = await HandoffTicketRepository(db).update(
            ticket_id, status=payload.status, agent_note=payload.agent_note
        )
        if ticket is None:
            raise HTTPException(status_code=404, detail="ticket not found")
        await db.commit()
        return ticket
