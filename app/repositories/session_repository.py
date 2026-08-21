"""Conversation session and message persistence."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import utcnow
from app.repositories.models import MessageRow, SessionRow
from app.schemas.chat import ChatMessage


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _dumps(value: Any, default: Any) -> str:
    if value is None:
        value = default
    return json.dumps(value, ensure_ascii=False, default=str)


class SessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_or_create(self, session_id: str, user_id: str) -> SessionRow:
        row = await self._session.get(SessionRow, session_id)
        if row is None:
            row = SessionRow(session_id=session_id, user_id=user_id)
            self._session.add(row)
            await self._session.flush()
        return row

    async def recent_messages(self, session_id: str, *, limit: int = 20) -> list[ChatMessage]:
        result = await self._session.execute(
            select(MessageRow)
            .where(MessageRow.session_id == session_id)
            .order_by(MessageRow.id.desc())
            .limit(limit)
        )
        rows = list(reversed(result.scalars().all()))
        messages: list[ChatMessage] = []
        for row in rows:
            messages.append(
                ChatMessage(
                    role=row.role,  # type: ignore[arg-type]
                    content=row.content,
                    citations=_loads(row.citations_json, []),
                    trace=_loads(row.trace_json, []),
                    meta=_loads(row.meta_json, {}),
                )
            )
        return messages

    async def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        citations: list[Any] | None = None,
        trace: list[dict[str, Any]] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self._session.add(
            MessageRow(
                session_id=session_id,
                role=role,
                content=content,
                citations_json=_dumps(citations, []) if citations is not None else None,
                trace_json=_dumps(trace, []) if trace is not None else None,
                meta_json=_dumps(meta, {}) if meta is not None else None,
            )
        )
        row = await self._session.get(SessionRow, session_id)
        if row is not None:
            row.updated_at = utcnow()

    async def save_summary(self, session_id: str, summary: str) -> None:
        row = await self._session.get(SessionRow, session_id)
        if row is not None:
            row.summary = summary
            row.updated_at = utcnow()
