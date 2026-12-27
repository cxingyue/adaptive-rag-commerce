"""Application service layer (lazy exports to avoid package import cycles)."""

from __future__ import annotations

from typing import Any

__all__ = ["AppContainer", "ChatService", "build_container"]


def __getattr__(name: str) -> Any:
    if name == "ChatService":
        from app.services.chat_service import ChatService

        return ChatService
    if name in {"AppContainer", "build_container"}:
        from app.services import container

        return getattr(container, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
