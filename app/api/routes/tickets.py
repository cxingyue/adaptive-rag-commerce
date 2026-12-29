"""User-facing handoff ticket API: create, view own progress, cancel, confirm."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.dependencies import get_container
from app.core.ids import new_id
from app.repositories.handoff_repository import HandoffTicketRepository
from app.repositories.session_repository import SessionRepository
from app.services.container import AppContainer
from app.services.handoff_service import HandoffService

router = APIRouter(prefix="/tickets", tags=["tickets"])


class TicketCreateInput(BaseModel):
    reason: str = Field(min_length=1, max_length=200)
    session_id: str = Field(default="", max_length=64)
    category: str | None = Field(default=None, max_length=32)
    trigger: str = Field(default="user_request", max_length=32)
    related_order_id: str = Field(default="", max_length=32)


async def _public_ticket(container: AppContainer, ticket_id: str, user_id: str) -> dict:
    async with container.session_factory() as db:
        ticket = await HandoffTicketRepository(db).get(ticket_id)
        if ticket is None or ticket.user_id != user_id:
            raise HTTPException(status_code=404, detail="ticket not found")
        return await HandoffService(db).public_view(ticket)


@router.get("", response_model=list[dict])
@router.get("/mine", response_model=list[dict])
async def list_my_tickets(
    user_id: str = "u_demo",
    limit: int = 50,
    container: AppContainer = Depends(get_container),
) -> list[dict]:
    async with container.session_factory() as db:
        service = HandoffService(db)
        tickets = await HandoffTicketRepository(db).list(user_id=user_id, limit=limit)
        return [await service.public_view(t) for t in tickets]


@router.post("", response_model=dict)
async def create_my_ticket(
    payload: TicketCreateInput,
    user_id: str = "u_demo",
    container: AppContainer = Depends(get_container),
) -> dict:
    session_id = payload.session_id or f"sess_web_{new_id()[:8]}"
    async with container.session_factory() as db:
        service = HandoffService(db)
        ticket, deduped = await service.request_handoff(
            user_id=user_id,
            session_id=session_id,
            reason=payload.reason,
            trigger=payload.trigger or "user_request",
            category=payload.category,
            related_order_id=payload.related_order_id,
        )
        await db.commit()
        return {**(await service.public_view(ticket)), "deduped": deduped}


@router.get("/{ticket_id}", response_model=dict)
async def get_my_ticket(
    ticket_id: str,
    user_id: str = "u_demo",
    container: AppContainer = Depends(get_container),
) -> dict:
    view = await _public_ticket(container, ticket_id, user_id)
    async with container.session_factory() as db:
        ticket = await HandoffTicketRepository(db).get(ticket_id)
        assert ticket is not None
        messages = await SessionRepository(db).recent_messages(ticket.session_id, limit=8)
        view["preview"] = [f"{m.role}: {m.content[:220]}" for m in messages]
    return view


@router.post("/{ticket_id}/cancel", response_model=dict)
async def cancel_my_ticket(
    ticket_id: str,
    user_id: str = "u_demo",
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        service = HandoffService(db)
        ticket = await service.user_cancel(ticket_id, user_id)
        await db.commit()
        return await service.public_view(ticket)


@router.post("/{ticket_id}/confirm-resolve", response_model=dict)
async def confirm_my_ticket(
    ticket_id: str,
    user_id: str = "u_demo",
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        service = HandoffService(db)
        ticket = await service.user_confirm_resolve(ticket_id, user_id)
        await db.commit()
        return await service.public_view(ticket)


@router.post("/{ticket_id}/reopen", response_model=dict)
async def reopen_my_ticket(
    ticket_id: str,
    user_id: str = "u_demo",
    container: AppContainer = Depends(get_container),
) -> dict:
    async with container.session_factory() as db:
        service = HandoffService(db)
        ticket = await service.user_reopen(ticket_id, user_id)
        await db.commit()
        return await service.public_view(ticket)
