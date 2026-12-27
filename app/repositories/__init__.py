"""Persistence layer (lazy exports to avoid package import cycles)."""

from __future__ import annotations

from typing import Any

__all__ = ["OrderRepository", "SessionRepository"]


def __getattr__(name: str) -> Any:
    if name == "OrderRepository":
        from app.repositories.order_repository import OrderRepository

        return OrderRepository
    if name == "SessionRepository":
        from app.repositories.session_repository import SessionRepository

        return SessionRepository
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
