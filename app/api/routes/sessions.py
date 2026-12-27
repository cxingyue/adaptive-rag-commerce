"""Conversation history routes: list sessions and read their messages."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select

from app.api.dependencies import get_container
from app.repositories.models import ActionProposalRow, MessageRow, SessionRow
from app.repositories.session_repository import SessionRepository
from app.schemas.chat import ChatMessage
from app.services.container import AppContainer

router = APIRouter(prefix="/sessions", tags=["sessions"])


class SessionSummary(BaseModel):
    session_id: str
    summary: str
    created_at: datetime
    updated_at: datetime
    first_message: str


class SessionDetail(BaseModel):
    session_id: str
    summary: str
    messages: list[ChatMessage]


@router.get("", response_model=list[SessionSummary])
async def list_sessions(
    user_id: str = "u_demo",
    limit: int = 50,
    container: AppContainer = Depends(get_container),
) -> list[SessionSummary]:
    """List a user's sessions newest-first, with the first user message as title."""
    async with container.session_factory() as db:
        rows = (
            (
                await db.execute(
                    select(SessionRow)
                    .where(SessionRow.user_id == user_id)
                    .order_by(SessionRow.updated_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        result: list[SessionSummary] = []
        for row in rows:
            first = (
                await db.execute(
                    select(MessageRow.content)
                    .where(
                        MessageRow.session_id == row.session_id,
                        MessageRow.role == "user",
                    )
                    .order_by(MessageRow.id.asc())
                    .limit(1)
                )
            ).scalar()
            result.append(
                SessionSummary(
                    session_id=row.session_id,
                    summary=row.summary or "",
                    created_at=row.created_at,
                    updated_at=row.updated_at,
                    first_message=first or "",
                )
            )
        return result


@router.get("/{session_id}", response_model=SessionDetail)
async def get_session(
    session_id: str,
    user_id: str = "u_demo",
    container: AppContainer = Depends(get_container),
) -> SessionDetail:
    """Return one session's full message history in chronological order."""
    async with container.session_factory() as db:
        row = await db.get(SessionRow, session_id)
        if row is None or row.user_id != user_id:
            raise HTTPException(status_code=404, detail="session not found")
        messages = await SessionRepository(db).recent_messages(session_id, limit=200)
        return SessionDetail(
            session_id=row.session_id,
            summary=row.summary or "",
            messages=messages,
        )


@router.delete("/{session_id}")
async def delete_session(
    session_id: str,
    user_id: str = "u_demo",
    container: AppContainer = Depends(get_container),
) -> dict[str, str]:
    """Delete one local session together with its messages and pending actions."""
    async with container.session_factory() as db:
        row = await db.get(SessionRow, session_id)
        if row is None or row.user_id != user_id:
            raise HTTPException(status_code=404, detail="session not found")
        await db.execute(delete(MessageRow).where(MessageRow.session_id == session_id))
        await db.execute(
            delete(ActionProposalRow).where(ActionProposalRow.session_id == session_id)
        )
        await db.delete(row)
        await db.commit()
    return {"deleted": session_id}
